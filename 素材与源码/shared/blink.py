"""眨眼检测（L2 实时性轴的一部分）。

判据：以 YuNet 双眼关键点为中心取两个小方块，量 `p90(|Sobel_y|)`（眼睑/睫毛的竖边），
再把当前值与前 1 秒中位比 —— 闭上时掉到 ~0.5~0.75，睁开回到 ~1.0。

**这一段是试出来的，不是想出来的**（2026-12-01，7 条真人样本 + 1 条翻拍）：
- v1 整条眼带（眉毛到鼻梁）p90：7 人全 0~1 次/135 秒 —— 带子里眉毛/镜框的强边不跟着眨；
- v2 眼中心小块 + "必须重新武装"的严格状态机：0~3 次 —— 信号里有下探，但一次下探后常常
  只回到 0.90，被当成"没回升"作废；
- v3（本文件）drop=0.20 / close≤3 帧 / recover=0.85 / 基线 1 秒：中位 **2.52 次/10s**
  （真人正常 2.5~3.3），翻拍样本 **0 次**；7 人里 5 人 ≥1 次/10s。

**能力边界（必须知道）**：
- p01/p05 这类强时域降噪的摄像头只有 0.4~0.6 次/10s，所以窗口必须放到 **30 秒**，
  10 秒窗口会对真人误报"没眨眼"；
- 因此它只做**提示**，不参与"是否 AI 合成"的判决，也不能单独定罪。
"""
from __future__ import annotations

import statistics as st
from collections import deque

import cv2
import numpy as np

# 眼中心方块相对脸宽的比例（横向半宽、纵向半高）
EYE_HALF_W = 0.11
EYE_HALF_H = 0.077


def eye_energy(gray: np.ndarray, eyes) -> float:
    """两只眼睛小方块内 `p90(|Sobel_y|)` 的较大值；取不到返回 nan。

    `eyes` 是 [(cx, cy), (cx, cy)]（YuNet 的第 1、2 个关键点）。取较大值是因为
    眨眼是双眼同闭，而侧脸时远侧那只眼本来就没有结构。
    """
    if gray is None or getattr(gray, "size", 0) == 0 or not eyes:
        return float("nan")
    h, w = gray.shape[:2]
    vals: list[float] = []
    # 用双眼间距推脸宽：YuNet 的框有时比脸窄，直接拿框宽会让方块偏大/偏小
    try:
        (x1, y1), (x2, y2) = eyes[0], eyes[1]
        span = float(np.hypot(x2 - x1, y2 - y1))
    except Exception:  # noqa: BLE001
        span = 0.0
    half = max(4, int(span * 0.55)) if span > 8 else 12
    half_h = max(3, int(half * (EYE_HALF_H / EYE_HALF_W)))
    for cx, cy in eyes:
        x0, x1_ = max(0, int(cx - half)), min(w, int(cx + half))
        y0, y1_ = max(0, int(cy - half_h)), min(h, int(cy + half_h))
        if x1_ - x0 < 6 or y1_ - y0 < 4:
            continue
        roi = cv2.GaussianBlur(gray[y0:y1_, x0:x1_], (0, 0), 1.2)
        vals.append(float(np.percentile(np.abs(cv2.Sobel(roi, cv2.CV_32F, 0, 1, ksize=3)), 90)))
    return max(vals) if vals else float("nan")


class BlinkTracker:
    """按帧喂能量值，攒成"最近 30 秒眨了几次"。"""

    def __init__(self, fps: float = 12.0, drop: float = 0.20, base_s: float = 1.0,
                 close_s: float = 0.25, recover: float = 0.85, window_s: float = 30.0,
                 min_cover: float = 0.5):
        self.fps = float(fps)
        self.drop = float(drop)
        self.recover = float(recover)
        self.close_frames = max(2, int(close_s * self.fps))
        self.window_s = float(window_s)
        self._base_n = max(4, int(base_s * self.fps))
        self._hist: list[float] = []
        self._events: deque[float] = deque()
        self._t = 0.0
        self._down = 0          # 处于"下探"状态的帧数
        self._floor = 1.0       # 这次下探的最低比值
        # "看得见眼睛"的帧占比。低于 min_cover 时结论是 unknown 而不是 none：
        # 测不到 ≠ 没眨眼（p01/p05 那种强降噪摄像头、侧脸、逆光都会测不到）。
        self.min_cover = float(min_cover)
        self._frames = 0
        self._covered = 0

    def push(self, energy: float) -> None:
        self._t += 1.0 / self.fps
        self._frames += 1
        if energy != energy:  # nan：这一帧没脸（或没眼），不更新基线也不判
            return
        self._covered += 1
        prev = [v for v in self._hist[-self._base_n:] if v == v]
        if len(prev) >= 4:
            base = st.median(prev)
            if base > 1e-6:
                r = energy / base
                if self._down == 0:
                    if r <= 1.0 - self.drop:
                        self._down, self._floor = 1, r
                else:
                    self._down += 1
                    self._floor = min(self._floor, r)
                    if r >= self.recover:
                        if self._down <= self.close_frames:
                            self._events.append(self._t - self._down / self.fps)
                        self._down, self._floor = 0, 1.0
                    elif self._down > self.close_frames:
                        # 一直不回升：眯眼或瞬态被抹平，不算一次
                        self._down, self._floor = 0, 1.0
        self._hist.append(energy)
        if len(self._hist) > self._base_n * 4:
            self._hist = self._hist[-self._base_n * 4:]
        horizon = self._t - self.window_s
        while self._events and self._events[0] < horizon:
            self._events.popleft()

    def state(self) -> dict:
        # 预热到窗口的 2/3（30s 窗口即 20s）才敢说"没眨眼"
        warm = self._t < self.window_s * 2.0 / 3.0
        n = len(self._events)
        cover = (self._covered / self._frames) if self._frames else 0.0
        if warm:
            st = "warming"
        elif n >= 1:
            st = "ok"
        elif cover < self.min_cover:
            # 大部分帧根本没测到眼睛 → 只能说"不知道"，不能说"没眨眼"。
            st = "unknown"
        else:
            st = "none"
        return {
            "count": n,
            "state": st,
            "seconds": round(self._t, 1),
            "window_s": int(self.window_s),
            "cover": round(cover, 3),
        }
