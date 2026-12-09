"""整脸生成轴的**打分器**（负责读盘，不被 `analyze()` 直接调用）。

分工：
    generated_scorer.build()   ← 启动时调一次，读 onnx + 权重（慢、吃盘，允许）
    generated_head.analyze()   ← 每次复核调，纯计算（快、不读盘，契约要求）

预处理必须与训练严格一致，否则分数不可比。训练链（`tools/fit_head.py`）是：
    patch(BGR, 人脸+22% 边距)
      → JPEG q90 往返
      → 缩 224（原图>224 用 INTER_AREA，否则 INTER_CUBIC）
      → BGR→RGB
      → (x/255 − MEAN)/STD，CHW
      → gend_feat.onnx 取 `/head/Div_output_0`（1024 维）
      → ((f − mean)/scale)·w + b

任何一步偷懒（比如省掉 q90、换成 INTER_LINEAR），分数就会系统性偏移——
这里踩过一次：q90 与 raw 差 0.37 分、q60 反而更高，说明这一轴对高频很敏感。
"""
from __future__ import annotations

import os
import pathlib

import cv2
import numpy as np

#: `素材与源码\server\core\face\generated_scorer.py` → 仓库根
WS = pathlib.Path(__file__).resolve().parents[4]
_OLD_FEAT = WS / "_对话与产物" / "模型" / "gend_feat.onnx"
#: 判定头由 `素材与源码\tools\fit_head.py` 产出（13 KB，可入库）
_OLD_HEAD = WS / "鉴真基线测试" / "结果" / "验收" / "face_gen_head.npz"


def _resolve(name: str, old: pathlib.Path) -> pathlib.Path:
    """模型文件路径：优先 `$SHENYING_MODELS\\face\\<name>`，其次历史位置。

    为 48 号文档的"方案 B"（模型外置到 `models\\`）准备：launcher 用环境变量
    把 `models\\` 指过去，进程照常启动。
    两个位置都没有文件时返回候选路径本身——调用方按"文件不存在"报错，
    **不在这里静默降级**（降级会让演示时以为"能用"，实际是"仅供参考"）。
    """
    root = (os.environ.get("SHENYING_MODELS") or "").strip()
    if not root:
        return old
    cand = pathlib.Path(root) / "face" / name
    if cand.is_file():
        return cand
    # 打包验收时打开：`SHENYING_MODELS_STRICT=1` 就绝不回退，
    # 免得"包里少了模型、却悄悄用了仓库里的那份"这种假绿。
    if (os.environ.get("SHENYING_MODELS_STRICT") or "").strip() not in ("", "0", "false"):
        return cand
    return old if old.is_file() else cand


FEAT_ONNX = _resolve("gend_feat.onnx", _OLD_FEAT)
HEAD_NPZ = _resolve("face_gen_head.npz", _OLD_HEAD)


def paths() -> dict[str, str]:
    """当前实际使用的两个模型路径＋解析来源，给启动日志用。"""
    env = (os.environ.get("SHENYING_MODELS") or "").strip()
    return {
        "shenying_models": env or "(未设置)",
        "feat_onnx": str(FEAT_ONNX),
        "feat_ok": str(FEAT_ONNX.is_file()),
        "head_npz": str(HEAD_NPZ),
        "head_ok": str(HEAD_NPZ.is_file()),
    }

MEAN = np.array([0.48145466, 0.4578275, 0.40821073], dtype=np.float32)
STD = np.array([0.26862954, 0.26130258, 0.27577711], dtype=np.float32)
SIZE = 224

#: 训练时人为放大的"疑似"阈值（FairFace 全集 FPR 0.76%、东亚 1.33%、TPR 95.1%）
THR = 7.40

FEAT_NAME = "/head/Div_output_0"


def _to_224(img_bgr: np.ndarray) -> np.ndarray:
    interp = cv2.INTER_AREA if max(img_bgr.shape[:2]) > SIZE else cv2.INTER_CUBIC
    return cv2.resize(img_bgr, (SIZE, SIZE), interpolation=interp)


def _jpeg(bgr: np.ndarray, q: int = 90) -> np.ndarray:
    ok, buf = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), q])
    return cv2.imdecode(buf, cv2.IMREAD_COLOR) if ok else bgr


def preprocess(patch_bgr: np.ndarray) -> np.ndarray:
    """patch → (1,3,224,224) float32。与训练链一致。"""
    img = cv2.cvtColor(_to_224(_jpeg(patch_bgr, 90)), cv2.COLOR_BGR2RGB)
    x = (img.astype(np.float32) / 255.0 - MEAN) / STD
    return x.transpose(2, 0, 1)[None, ...].astype(np.float32)


class Scorer:
    """惰性持有 onnx 会话与线性头；`__call__` 只做推理。"""

    def __init__(self, feat_onnx: pathlib.Path | None = None,
                 head_npz: pathlib.Path | None = None):
        import onnxruntime as ort

        self.head_path = head_npz or HEAD_NPZ
        z = np.load(self.head_path, allow_pickle=True)
        self.w = z["w"].astype(np.float32)
        self.b = float(z["b"])
        self.mean = z["mean"].astype(np.float32)
        self.scale = z["scale"].astype(np.float32)
        self.thr = float(z["thr"]) if "thr" in z else THR

        providers = [p for p in ("CUDAExecutionProvider", "CPUExecutionProvider")
                     if p in ort.get_available_providers()]
        # 线程数必须封顶：默认 intra_op=逻辑核数（本机 24）在服务同时跑其它活时会互相抢，
        # 实测同一张补丁 24 线程 2853 ms、8 线程 644 ms、4 线程 815 ms、2 线程 1526 ms。
        # 8 是这台机器（24 核）的甜点：比默认快 4.4 倍，且不会把复核器上游饿死。
        so = ort.SessionOptions()
        try:
            # 3号 17:05 的线程扫描（310px 真实补丁）：2/4/8 线程分数完全相同（-3.4719），
            # 墙钟 1540~1690 / 1024~1584 / 659~758 ms，占用核数 1.8~1.9 / 3.4~3.7 / 6.9~7.0。
            # 因为每次调用的 CPU 总量不变（≈4.3 秒），取哪档只影响"墙钟 ↔ 同时抢几个核"。
            # 我 16:50 先定 2，理由是少抢核；但 2 线程墙钟 2.1~2.4s 贴着 3.0s 预算，
            # 机器一忙就会掉进"超时无证据"。定 4：墙钟约 1.0~1.5s、留一倍余量，
            # 而均摊 CPU 一样（4.3 CPU 秒 / 12 秒 ≈ 0.36 核）。
            so.intra_op_num_threads = int(os.getenv("SHENYING_GENERATED_THREADS") or 4)
        except ValueError:
            so.intra_op_num_threads = 4
        so.inter_op_num_threads = 1
        self.sess = ort.InferenceSession(str(feat_onnx or FEAT_ONNX), so, providers=providers)
        self.input_name = self.sess.get_inputs()[0].name

    def score(self, patch_bgr: np.ndarray) -> float:
        feat = self.sess.run([FEAT_NAME], {self.input_name: preprocess(patch_bgr)})[0][0]
        return float(((feat.astype(np.float32) - self.mean) / self.scale) @ self.w + self.b)

    def __call__(self, patch_bgr):
        """`generated_head.analyze()` 期望的签名：(score, 说明)。阈值判定由 head 负责。"""
        try:
            return self.score(patch_bgr), ""
        except Exception as exc:                                  # noqa: BLE001
            return None, f"打分失败 {type(exc).__name__}: {exc}"


def build(feat_onnx: pathlib.Path | None = None,
          head_npz: pathlib.Path | None = None) -> Scorer:
    """启动时调一次；失败时抛给调用方（adapter 自己决定降级）。"""
    return Scorer(feat_onnx, head_npz)


def available() -> tuple[bool, str]:
    """给 adapter 做启动自检：文件在不在，别等到第一次复核才发现。"""
    if not FEAT_ONNX.exists():
        return False, f"缺特征模型 {FEAT_ONNX}"
    if not HEAD_NPZ.exists():
        return False, f"缺判定头 {HEAD_NPZ}"
    return True, "ok"


if __name__ == "__main__":
    import sys
    import time

    ok, why = available()
    print("自检:", ok, why)
    if not ok:
        sys.exit(1)
    sc = build()
    print(f"判定头就位：thr={sc.thr:.2f}")
    for h, w in ((224, 224), (397, 397)):
        dummy = np.random.randint(0, 255, (h, w, 3), dtype=np.uint8)
        t0 = time.perf_counter()
        s, why2 = sc(dummy)
        print(f"  {w}px 随机图 score={s:+.2f}  {(time.perf_counter()-t0)*1000:.0f} ms  {why2}")
