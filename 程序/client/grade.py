"""客户端侧退化判档——只回答一个问题：这一帧要不要锐化。

## 为什么客户端也要算这个

`server/core/degradation.py` 的档位是**服务端**算的（要 hf_ratio/blockiness，
每帧一次 FFT）。但锐化发生在抓帧线程里，那一帧还没上行，服务端还没见过它。

2026-12-03 用的是"人脸短边 ≥150px 就锐化"，结果 2026-12-04 现场翻车：
一条**清晰的**换脸视频（grade 0）也被 USM，而 USM 会伪造高频、把合成感抹掉——

    同一批补丁：原样 0.942(ai) → 锐化 0.8 **0.889(human)** → 锐化 0.4 0.937

也就是说闸门按尺寸开，等于"对清晰的假脸也下手"。闸门必须同时看**糊不糊**。

## 与 server 的关系

这里是 `server/core/degradation.py` 的**子集实现**：只算 `edge_density`
（Canny 50/120 的边缘像素占比），用同一张分层阈值表判 0/1/2，不算
`hf_ratio`/`blockiness`（要 FFT，而这里只需要"糊不糊"）。

阈值表必须与 server 一致，`tools/test_sharpen_gate.py` 会 import 两边逐值比对，
改了一边忘了另一边会直接红。
"""

from __future__ import annotations

import cv2
import numpy as np

# 与 server/core/degradation.py::_SIZE_BANDS 逐值相同（测试会校验）。
# (人脸短边上限, T_clear, T_mild)
SIZE_BANDS = (
    (128, 0.1031, 0.0845),
    (192, 0.0839, 0.0645),
    (288, 0.0619, 0.0472),
    (None, 0.0638, 0.0480),
)
T_EDGE_CLEAR = 0.130
T_EDGE_MILD = 0.090


def thresholds(face_px: int | None) -> tuple[float, float]:
    """按人脸短边返回 (T_clear, T_mild)；不知道尺寸就用中庸值。"""
    if not face_px:
        return T_EDGE_CLEAR, T_EDGE_MILD
    for upper, t_clear, t_mild in SIZE_BANDS:
        if upper is None or face_px < upper:
            return t_clear, t_mild
    return T_EDGE_CLEAR, T_EDGE_MILD


def grade_of_edge(edge_density: float, face_px: int | None = None) -> int:
    """0=清晰 / 1=轻微平滑 / 2=重度平滑。语义与 server 的 `grade_of` 一致。"""
    t_clear, t_mild = thresholds(face_px)
    if edge_density >= t_clear:
        return 0
    if edge_density >= t_mild:
        return 1
    return 2


def edge_density(bgr: np.ndarray) -> float:
    if bgr is None or getattr(bgr, "size", 0) == 0:
        return 0.0
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY) if bgr.ndim == 3 else bgr
    if min(gray.shape[:2]) < 16:
        return 0.0
    edges = cv2.Canny(gray, 50, 120)
    return float((edges > 0).mean())


def estimate_grade(bgr: np.ndarray, face_px: int | None = None) -> int:
    """给抓帧线程用的快捷入口：一次 Canny 就出档位。"""
    return grade_of_edge(edge_density(bgr), face_px)
