"""`server.core.blink` 的转发层。

判据模块放在 `shared/` 是因为**客户端**才算得出眨眼：眼中心来自 YuNet 关键点，
而服务端只收到裁好的人脸补丁、没有关键点。放 shared 让两边用同一份代码，
避免"离线调的参数"和"线上跑的代码"漂成两套。
"""
from __future__ import annotations

from shared.blink import EYE_HALF_H, EYE_HALF_W, BlinkTracker, eye_energy

__all__ = ["BlinkTracker", "eye_energy", "EYE_HALF_W", "EYE_HALF_H"]
