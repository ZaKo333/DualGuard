"""轻量人脸检测（YuNet），只回答一个问题：这一格里有没有脸、脸占多大。

为什么不自己写启发式（肤色、椭圆）就够：肤色在不同灯光、白平衡、人种下漂得很厉害，
而"选错格"的代价是整段检测都在看错的人。YuNet 才 232KB、CPU 单帧几毫秒，用它省心。

为什么不用 OpenCV 的 Haar：OpenCV 5.x 已经**移除**了 `cv2.CascadeClassifier`
（`cv2.data.haarcascades` 目录里也只剩 `__init__.py`），老教程的写法在这个环境里
直接 AttributeError。这里走 `cv2.FaceDetectorYN`，它是 OpenCV 自带的 DNN 前端，
不需要额外的 onnxruntime 依赖——打包体积不用再涨十几兆。

模型文件缺失或加载失败时 `available` 为 False，调用方退化成纯运动打分，不崩。
"""

from __future__ import annotations

import sys
import threading
from pathlib import Path

import numpy as np


def model_path() -> Path | None:
    """找 YuNet 模型：开发时在仓库 models/ 下，打包后在 _internal/models/ 下。"""
    names = ("models/yunet.onnx",)
    roots: list[Path] = []
    here = Path(__file__).resolve().parent.parent      # 程序/
    roots.append(here)
    base = getattr(sys, "_MEIPASS", None)
    if base:
        roots.append(Path(base))
    exe = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else None
    if exe:
        roots.append(exe / "_internal")
        roots.append(exe)
    for r in roots:
        for n in names:
            p = r / n
            if p.exists() and p.stat().st_size > 10_000:
                return p
    return None


def ascii_model_path(p: Path) -> Path:
    """把模型复制到 **ASCII 且可写** 的临时目录再交给 OpenCV。

    OpenCV 的 DNN/ONNX 解析在 Windows 走窄字符 fopen，`cv2.FaceDetectorYN.create(路径)`
    遇到中文路径只会丢一句 `Can't read ONNX file`，上层看到的是"一直没脸"。
    以前的绕法是复制到 `tempfile.gettempdir()`，但中文用户名 / TEMP 不可写（会静默退回
    cwd，而 cwd 也是中文）两种情况都会再踩一次。2026-12-12 起统一走 shared.ascii_tmp：
    候选目录逐个真写探针 + 要求纯 ASCII，都不可用时退回原路径（由调用方报降级）。
    """
    try:
        from shared.ascii_tmp import ascii_copy          # noqa: PLC0415 - 延迟导入
        return ascii_copy(Path(p), "shenying_yunet")
    except Exception:                                   # noqa: BLE001 - 兜底老逻辑
        pass
    try:
        str(p).encode("ascii")
        return p
    except UnicodeEncodeError:
        pass
    import hashlib
    import shutil
    import tempfile

    tag = hashlib.md5(str(p).encode("utf-8")).hexdigest()[:10]
    dst = Path(tempfile.gettempdir()) / f"shenying_yunet_{tag}.onnx"
    if not dst.exists() or dst.stat().st_size != p.stat().st_size:
        shutil.copyfile(p, dst)
    return dst


class FaceDet:
    """包一层 `cv2.FaceDetectorYN`，带缓存和失败降级。"""

    def __init__(self, score_thr: float = 0.6, nms_thr: float = 0.3, top_k: int = 50) -> None:
        self.score_thr = score_thr
        self.nms_thr = nms_thr
        self.top_k = top_k
        self.reason = ""
        self._det = None
        self._size: tuple[int, int] | None = None
        self._lock = threading.Lock()
        self._tried = False

    @property
    def available(self) -> bool:
        self._ensure()
        return self._det is not None

    def _ensure(self) -> None:
        if self._det is not None or self._tried:
            return
        self._tried = True
        try:
            import cv2

            # OpenCV 5 的新图引擎会对每个 session 打一行 target 不支持的 WARN，
            # 界面日志里刷屏没用，直接压掉（真出错时 create() 会抛，压不掉错误）
            try:
                cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_ERROR)
            except Exception:  # noqa: BLE001
                pass

            if not hasattr(cv2, "FaceDetectorYN"):
                self.reason = "当前 OpenCV 没有 FaceDetectorYN"
                return
            p = model_path()
            if p is None:
                self.reason = "找不到 models/yunet.onnx"
                return
            self._det = cv2.FaceDetectorYN.create(str(ascii_model_path(p)), "", (320, 320),
                                                  self.score_thr, self.nms_thr, self.top_k)
        except Exception as e:  # noqa: BLE001
            self.reason = f"{type(e).__name__}: {e}"
            self._det = None

    def _detect_raw(self, bgr: np.ndarray) -> list[tuple[int, int, int, int, float]]:
        """单方向检测，返回输入图坐标的框。"""
        h, w = bgr.shape[:2]
        with self._lock:
            # setInputSize 每次都设：会议窗口大小一变，缓存就失效，不设会直接崩
            if self._size != (w, h):
                self._det.setInputSize((w, h))
                self._size = (w, h)
            try:
                _n, faces = self._det.detect(bgr)
            except Exception:  # noqa: BLE001
                return []
        if faces is None:
            return []
        out = []
        for f in faces:
            x, y, fw, fh = (float(v) for v in f[:4])
            out.append((int(x), int(y), int(fw), int(fh), float(f[14]) if len(f) > 14 else 0.0))
        return out

    def detect(self, bgr: np.ndarray, rotations: bool = True) -> list[tuple[int, int, int, int, float]]:
        """返回 [(x, y, w, h, score), ...]，坐标为输入图坐标。

        `rotations=True` 时正立方向没找到脸就依次试 90/180/270 度并**把框映射回原坐标**。
        真实会议里手机横放、摄像头倒装都会让人脸倒 90 度，YuNet 只认正立脸，
        不试旋转就会得到"画面里明明有人却一直没脸"——2026-11-29 真机就是这样翻车的。
        """
        if bgr is None or bgr.size == 0:
            return []
        self._ensure()
        if self._det is None:
            return []
        h, w = bgr.shape[:2]
        if w < 16 or h < 16:
            return []
        out = self._detect_raw(bgr)
        if out or not rotations:
            return out

        import cv2

        for rot in (cv2.ROTATE_90_CLOCKWISE, cv2.ROTATE_90_COUNTERCLOCKWISE, cv2.ROTATE_180):
            turned = cv2.rotate(bgr, rot)
            got = self._detect_raw(turned)
            if not got:
                continue
            mapped = []
            for x, y, fw, fh, s in got:
                if rot == cv2.ROTATE_90_CLOCKWISE:
                    # dst[y'][x'] = src[y=H-1-x'][x=y']
                    mapped.append((y, h - (x + fw), fh, fw, s))
                elif rot == cv2.ROTATE_90_COUNTERCLOCKWISE:
                    # dst[y'][x'] = src[y=x'][x=W-1-y']
                    mapped.append((w - (y + fh), x, fh, fw, s))
                else:  # ROTATE_180
                    mapped.append((w - (x + fw), h - (y + fh), fw, fh, s))
            return mapped
        return []

    def detect_ex(self, bgr: np.ndarray) -> list[dict]:
        """返回带关键点的人脸：[{"box": (x,y,w,h), "score": s, "eyes": [(cx1,cy1),(cx2,cy2)] | None}]。

        关键点只给"双眼中心"（YuNet 输出 5 点：右眼、左眼、鼻尖、右嘴角、左嘴角），
        眨眼检测只需要眼睛在哪儿、不需要眼睑轮廓。旋转方向救回来的脸不给关键点——
        把 5 个点跟着转 90 度容易写错，宁可让眨眼这一路少一帧，也不要把坐标搞反。
        """
        if bgr is None or bgr.size == 0:
            return []
        self._ensure()
        if self._det is None:
            return []
        h, w = bgr.shape[:2]
        if w < 16 or h < 16:
            return []
        out: list[dict] = []
        with self._lock:
            if self._size != (w, h):
                self._det.setInputSize((w, h))
                self._size = (w, h)
            try:
                _n, faces = self._det.detect(bgr)
            except Exception:  # noqa: BLE001
                faces = None
        if faces is None:
            return out
        for f in faces:
            x, y, fw, fh = (float(v) for v in f[:4])
            eyes = None
            if len(f) >= 8:
                eyes = [(float(f[4]), float(f[5])), (float(f[6]), float(f[7]))]
            out.append({
                "box": (int(x), int(y), int(fw), int(fh)),
                "score": float(f[14]) if len(f) > 14 else 0.0,
                "eyes": eyes,
            })
        return out

    def biggest_ratio(self, bgr: np.ndarray) -> tuple[float, int]:
        """(最大人脸面积 / 输入面积, 人脸数)。没人脸返回 (0.0, 0)。"""
        dets = self.detect(bgr)
        if not dets:
            return 0.0, 0
        h, w = bgr.shape[:2]
        best = max(d[2] * d[3] for d in dets)
        return best / float(w * h), len(dets)
