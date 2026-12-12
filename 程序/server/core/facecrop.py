"""服务端侧的人脸裁剪：给"复核器"准备一张上游能认出来的脸。

为什么需要它：GenD（1.18GB 的 CLIP-L 深伪模型）要求输入是**清晰正脸**，
我们在上行链路上传的是"人像区 ROI"——宫格里人脸只占几十像素。实测直接送 ROI
会得到 `code=2102 未检测到人脸`，复核器 8 轮全部 `ok=0`：功能"在跑"，但一分
证据都没拿到。

客户端已经会把 `face_box` 一起发上来（相对 ROI 的坐标），但：
- 老版本客户端、命令行探针不带这个字段；
- 坐标是缩放后的，和客户端当时的 max_width 绑定，换个配置就对不上。
所以服务端保留一层自己的检测作为兜底：有框且框里能检出脸就直接用，检不出就
自己找一张最大的脸。宁可多花 6ms，也不要让"鉴伪这一路"空转。
"""

from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
import threading
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
_MODEL_CANDIDATES = (
    ROOT / "models" / "yunet.onnx",
    Path(getattr(__import__("sys"), "_MEIPASS", "")) / "models" / "yunet.onnx",
)


def _model_path() -> Path | None:
    for p in _MODEL_CANDIDATES:
        try:
            if p and p.is_file() and p.stat().st_size > 10_000:
                return p
        except OSError:
            continue
    return None


def _ascii_path(p: Path) -> Path:
    """把 ONNX 模型落到 ASCII 且可写的临时目录，再交给 OpenCV。

    细节见 `shared/ascii_tmp.py`：中文用户名、TEMP 不可写（静默退回 cwd）两种情况都会
    让 yuNet 读不到模型，而 OpenCV 只丢一句 `Can't read ONNX file`，看起来像"没脸"。
    """
    try:
        from shared.ascii_tmp import ascii_copy          # noqa: PLC0415
        return ascii_copy(Path(p), "sy_yunet")
    except Exception:                                   # noqa: BLE001
        pass
    try:
        str(p).encode("ascii")
        return p
    except UnicodeEncodeError:
        pass
    tmp = Path(tempfile.gettempdir()) / f"sy_yunet_{hashlib.md5(str(p).encode()).hexdigest()[:10]}.onnx"
    try:
        if not tmp.is_file() or tmp.stat().st_size != p.stat().st_size:
            shutil.copyfile(p, tmp)
        return tmp
    except OSError:
        # 最后一道兜底：TEMP 也写不进去时，宁可把原路径交给 OpenCV 试一次（新版可能能读），
        # 也不要在这里抛异常把"检测器初始化"整条打断 —— 那会表现成"一直没脸"。
        return p


class FaceCropper:
    """YuNet 检测 + 带边距裁剪。线程安全（`_ensure` 里加锁，detect 走同一把锁）。"""

    def __init__(self, score_thr: float = 0.6, out_size: int = 224, margin: float = 1.6):
        self.score_thr = float(score_thr)
        self.out_size = int(out_size)
        self.margin = float(margin)
        self._det = None
        self._lock = threading.Lock()
        self._failed = ""

    @property
    def available(self) -> bool:
        return self._ensure() is not None

    @property
    def reason(self) -> str:
        return self._failed

    def _ensure(self):
        if self._det is not None or self._failed:
            return self._det
        with self._lock:
            if self._det is not None or self._failed:
                return self._det
            path = _model_path()
            if path is None:
                self._failed = "找不到 models/yunet.onnx"
                return None
            try:
                cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_ERROR)
                self._det = cv2.FaceDetectorYN.create(
                    str(_ascii_path(path)), "", (320, 320), self.score_thr, 0.3, 5000
                )
            except Exception as e:  # noqa: BLE001
                self._failed = f"{type(e).__name__}: {e}"
            return self._det

    def detect(self, img: np.ndarray, box: tuple[int, int, int, int] | None = None,
               try_rotations: bool = True):
        """在 box 范围内（或整图）找最大的脸，返回原图坐标 (x, y, w, h) 或 None。

        `try_rotations=False` 时只试正立。用于"这块补丁里到底有没有脸"这类**判存在**
        的场景（T13 的模式 A 闸门）：补丁可能只是噪声/渐变/手，四个朝向都试会显著
        抬高把噪声框成脸的概率，而这里要的恰恰是"宁可不认"。
        """
        det = self._ensure()
        if det is None or img is None or img.size == 0:
            return None
        x0, y0, w0, h0 = box if box else (0, 0, img.shape[1], img.shape[0])
        x0 = max(0, min(int(x0), img.shape[1] - 1))
        y0 = max(0, min(int(y0), img.shape[0] - 1))
        w0 = max(1, min(int(w0), img.shape[1] - x0))
        h0 = max(1, min(int(h0), img.shape[0] - y0))
        roi = img[y0:y0 + h0, x0:x0 + w0]
        faces = self._detect_any(roi) if try_rotations else self._detect_once(roi)
        if not faces:
            return None
        best = max(faces, key=lambda f: float(f[2]) * float(f[3]))
        return (x0 + int(best[0]), y0 + int(best[1]), int(best[2]), int(best[3]))

    def _detect_any(self, roi: np.ndarray) -> list:
        """正立找不到就试 90/180/270 度，并把框映射回 roi 坐标。

        会议里手机横放、摄像头倒装都会让人脸倒 90 度；YuNet 只认正立脸，
        不试旋转就会"画面里明明有人却裁不出脸"，复核器随即报 2102。
        """
        got = self._detect_once(roi)
        if got:
            return got
        h, w = roi.shape[:2]
        for rot in (cv2.ROTATE_90_CLOCKWISE, cv2.ROTATE_90_COUNTERCLOCKWISE, cv2.ROTATE_180):
            turned = cv2.rotate(roi, rot)
            part = self._detect_once(turned)
            if not part:
                continue
            out = []
            for x, y, fw, fh in part:
                if rot == cv2.ROTATE_90_CLOCKWISE:
                    out.append((y, h - (x + fw), fh, fw))
                elif rot == cv2.ROTATE_90_COUNTERCLOCKWISE:
                    out.append((w - (y + fh), x, fh, fw))
                else:
                    out.append((w - (x + fw), h - (y + fh), fw, fh))
            return out
        return []

    def _detect_once(self, roi: np.ndarray) -> list:
        det = self._det
        with self._lock:
            try:
                det.setInputSize((roi.shape[1], roi.shape[0]))
                _, faces = det.detect(roi)
            except Exception:  # noqa: BLE001
                return []
        if faces is None:
            return []
        return [(int(f[0]), int(f[1]), int(f[2]), int(f[3])) for f in faces]

    def crop(self, img: np.ndarray, box=None) -> np.ndarray | None:
        """裁一张方形正脸图并缩放到 out_size（上游要 224×224）。"""
        rect = self.detect(img, box)
        if rect is None and box is not None and os.getenv("SHENYING_FACECROP_NO_FALLBACK") != "1":
            # 模块开头那段注释写着"检不出就自己找一张最大的脸"，但这步一直没实现：
            # 客户端给的 face_box 是**相对 ROI 的缩放后坐标**，和当时的 max_width 绑定，
            # 换个配置或老版本客户端就对不上，框里检不出 → 直接 None → 上游 2102。
            # 现场表现是"主链路认为脸不小（faces_too_small=0），复核却 94%~100% 空转"。
            # 兜底成本约 6ms，比空转一整夜便宜。
            #
            # 那个环境变量只用于复现"修复前"的统计（A/B 对照），生产环境不要设。
            rect = self.detect(img, None)
        if rect is None:
            return None
        x, y, w, h = rect
        cx, cy = x + w / 2.0, y + h / 2.0
        side = max(w, h) * self.margin
        half = side / 2.0
        X0, Y0 = int(round(cx - half)), int(round(cy - half))
        X1, Y1 = int(round(cx + half)), int(round(cy + half))
        pad_l, pad_t = max(0, -X0), max(0, -Y0)
        pad_r, pad_b = max(0, X1 - img.shape[1]), max(0, Y1 - img.shape[0])
        if pad_l or pad_t or pad_r or pad_b:
            img = cv2.copyMakeBorder(img, pad_t, pad_b, pad_l, pad_r, cv2.BORDER_REPLICATE)
            X0 += pad_l
            X1 += pad_l
            Y0 += pad_t
            Y1 += pad_t
        patch = img[max(0, Y0):Y1, max(0, X0):X1]
        if patch.size == 0:
            return None
        return cv2.resize(patch, (self.out_size, self.out_size), interpolation=cv2.INTER_CUBIC)
