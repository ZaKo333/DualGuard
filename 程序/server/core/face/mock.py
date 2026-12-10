"""假的人脸模块占位实现 —— 用来证明"外部模块接入"这条路径本身是通的。

它不是检测器，只是按契约返回一个随图像内容变化的伪概率，用于：
  - 验证 PluginFaceAnalyzer 能正确 import / 调用 / 收敛结果 / 处理异常；
  - 验证服务端 + 客户端的下行链路在"有人脸通道"时的表现；
  - 作为交付给外部接入方的最小可运行样板（照着这个签名写就能接上）。

启用方式（configs/server.yaml）：
    face:
      backend: plugin
      plugin_module: "server.core.face.mock:analyze"

外部同学交付时，把 plugin_module 换成他们的模块即可，服务端代码一行不用改。
"""

from __future__ import annotations

import hashlib
import time

import numpy as np


def analyze(frame_bgr: np.ndarray, meta: dict) -> dict:
    """契约：入参 BGR ndarray，返回 {"p_fake": 0~1, "conf": 0~1, "bbox": [x,y,w,h]|None}。"""
    if frame_bgr is None or getattr(frame_bgr, "size", 0) == 0:
        return {"p_fake": None, "conf": 0.0, "note": "空帧"}

    h, w = frame_bgr.shape[:2]
    # 用像素内容的哈希做伪随机，保证"同一帧结果稳定"（契约测试会检查确定性）
    digest = hashlib.md5(np.ascontiguousarray(frame_bgr).tobytes()).digest()
    p = digest[0] / 255.0
    time.sleep(0.01)  # 模拟一丢丢推理耗时
    return {
        "p_fake": round(float(p), 4),
        "conf": 0.9,
        "bbox": [int(w * 0.25), int(h * 0.15), int(w * 0.5), int(h * 0.6)],
        "note": "[MOCK] 占位实现，非真实检测",
        "mock": True,
    }
