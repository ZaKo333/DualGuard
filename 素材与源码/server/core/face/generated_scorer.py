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
FEAT_ONNX = WS / "_对话与产物" / "模型" / "gend_feat.onnx"
#: 判定头由 `素材与源码\tools\fit_head.py` 产出（13 KB，可入库）
HEAD_NPZ = WS / "鉴真基线测试" / "结果" / "验收" / "face_gen_head.npz"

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
            so.intra_op_num_threads = int(os.getenv("SHENYING_GENERATED_THREADS") or 8)
        except ValueError:
            so.intra_op_num_threads = 8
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
