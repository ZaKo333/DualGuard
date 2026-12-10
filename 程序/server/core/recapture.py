# -*- coding: utf-8 -*-
"""拍屏（翻拍屏幕）证据轴。

**这条轴回答的是"这张脸是被人用相机拍下来的屏幕像素，还是相机直接看到的人"**，
不是"是不是 AI 生成"。它和 GenD（语义合成痕迹）、SPSL（频域指纹）是三件事，
所以单独成轴、单独出证据，绝不参与"是否 AI"的加权。

为什么必须单列：2026-11-30 实测五种"动/不动"判据（像素差、框位移、ECC 残差、
FFT 峰值比、人脸归一化帧差）在翻拍上**全部失效**——屏幕像素栅格与相机采样之间的
拍频形成摩尔纹，帧间强度变化比真人眨一次眼大一个数量级。但摩尔纹本身是有结构的：
它在频域里表现为**成对对称的尖峰**，并且随着手/屏幕相对位移在帧间缓慢漂移。
这正是本模块要找的东西。

四个量（都只看人脸补丁，128~256 px 足够）：
1. `pairs`    频域成对对称尖峰数（摩尔纹的主证据）
2. `drift`    这些尖峰在帧间的位移（像素，摩尔纹会随视角缓慢移动）
3. `chroma`   高频段里 色度/亮度 能量比（屏幕子像素排布让色度在高频异常富集）
4. `lap`      Laplacian 方差 / 模糊后 Laplacian 方差（像素栅格的"尺度指纹"）

`classify()` 给三态：`screen`（拍到屏幕）、`direct`（直拍）、`unknown`（看不清）。
阈值来自 7 条直拍真人 + 1 段手机翻拍（见 tools/probe_recapture.py），
**样本很少，只用于提示，不单独定罪**——这条边界写在 classify 的 docstring 里。
"""
from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

SIZE = 256  # 统一到 256×256 再算频域：便宜（约 2.5ms/帧）且与补丁原始尺寸无关


@dataclass
class RecaptureConfig:
    # 2026-12-01 实测**分不开**，默认关闭。证据（20 帧/条，同一套代码）：
    #   屏幕翻拍（会议窗，摄像头对着显示器）：pairs 12 / chroma 2.26 / lap 7.37 / drift 0.0
    #   直拍真人 L0-p01：                        pairs 12 / chroma 2.48 / lap 18.49 / drift 0.0
    #   直拍真人 L0-p02：                        pairs 12 / chroma 1.81 / lap 19.96 / drift 1.0
    # 真人在每一项上都更"极端"——这四个量量到的还是清晰度/纹理，不是屏幕性。
    # 另外 `pairs` 这一定义本身有缺陷：实图像素谱天然关于中心对称，任何峰都有镜像孪生，
    # 于是它恒等于取到的峰数（饱和在 12）。要真做，得找"峰自身的晶格间距"或
    # 面板刷新拍频，且必须拿未经会议压缩的原始流。详见
    # `设计与开发文档\02-原理与口径\01-检测思路与判定口径.md` 第五节。
    enabled: bool = False
    # 平坦区高频占比阈值：真人直拍最大实测 0.352，手机拍屏 0.389，取中间值。
    # 样本各 1 条，宁可靠上（0.37）：误报"疑似拍屏"比漏报更烦人。
    screen_hfr: float = 0.37
    # 成对尖峰：峰值要高于环带中位数的多少倍才算"尖"
    peak_k: float = 6.0
    # 对称配对的容差（极角弧度、半径像素）
    pair_ang: float = 0.08
    pair_rad: float = 3.0
    # 判 screen 的门槛（2026-12-01 标定，见 probe_recapture 输出）
    screen_pairs: float = 8.0
    screen_drift: float = 0.6
    note: str = ""


def _prep(patch: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """返回 (灰度 float32, BGR uint8)，都缩放到 SIZE。"""
    img = patch
    if img.ndim == 2:
        gray = cv2.resize(img, (SIZE, SIZE), interpolation=cv2.INTER_AREA)
        bgr = cv2.cvtColor(gray.astype(np.uint8), cv2.COLOR_GRAY2BGR)
    else:
        bgr = cv2.resize(img[:, :, :3], (SIZE, SIZE), interpolation=cv2.INTER_AREA)
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    return gray.astype(np.float32), bgr


def _spectrum(gray: np.ndarray) -> tuple[np.ndarray, float]:
    """Hann 窗后的幅度谱（已 fftshift）与环带中位数。"""
    win = cv2.createHanningWindow((SIZE, SIZE), cv2.CV_32F)
    mag = np.abs(np.fft.fftshift(np.fft.fft2(gray * win)))
    yy, xx = np.mgrid[0:SIZE, 0:SIZE]
    r = np.hypot(xx - SIZE / 2, yy - SIZE / 2)
    rmax = SIZE / 2.0
    ring = mag[(r > 0.10 * rmax) & (r < 0.48 * rmax)]
    return mag, float(np.median(ring)) if ring.size else 1.0


def _peaks(mag: np.ndarray, med: float, k: float) -> list[tuple[float, float, float]]:
    """环带内的显著峰 → [(x, y, 幅度)]，按幅度降序取前 24 个。"""
    yy, xx = np.mgrid[0:SIZE, 0:SIZE]
    r = np.hypot(xx - SIZE / 2, yy - SIZE / 2)
    rmax = SIZE / 2.0
    band = ((r > 0.10 * rmax) & (r < 0.48 * rmax)).astype(np.uint8)
    dil = cv2.dilate((mag > k * med).astype(np.uint8), np.ones((5, 5), np.uint8))
    peaks = np.argwhere((mag > k * med) & (dil > 0) & (band > 0))
    out = [(float(x), float(y), float(mag[y, x])) for y, x in peaks]
    out.sort(key=lambda t: -t[2])
    return out[:24]


def _pairs(peaks: list[tuple[float, float, float]], cfg: RecaptureConfig) -> int:
    """关于中心成对对称的峰有几对（摩尔纹在频域是共轭/对称的两点）。"""
    cx = cy = SIZE / 2.0
    cnt = 0
    used: set[int] = set()
    for i, (x1, y1, _a1) in enumerate(peaks):
        if i in used:
            continue
        ang1 = np.arctan2(y1 - cy, x1 - cx)
        rad1 = np.hypot(x1 - cx, y1 - cy)
        for j in range(i + 1, len(peaks)):
            if j in used:
                continue
            x2, y2, _a2 = peaks[j]
            ang2 = np.arctan2(y2 - cy, x2 - cx)
            rad2 = np.hypot(x2 - cx, y2 - cy)
            dang = abs(np.arctan2(np.sin(ang1 - ang2 - np.pi), np.cos(ang1 - ang2 - np.pi)))
            if dang <= cfg.pair_ang and abs(rad1 - rad2) <= cfg.pair_rad:
                cnt += 1
                used.add(i)
                used.add(j)
                break
    return cnt


def _chroma_ratio(bgr: np.ndarray) -> float:
    """高频段色度能量 / 高频段亮度能量。屏幕子像素让色度在高频异常富集。"""
    ycc = cv2.cvtColor(bgr, cv2.COLOR_BGR2YCrCb).astype(np.float32)
    win = cv2.createHanningWindow((SIZE, SIZE), cv2.CV_32F)
    yy, xx = np.mgrid[0:SIZE, 0:SIZE]
    r = np.hypot(xx - SIZE / 2, yy - SIZE / 2)
    hi = r > 0.32 * (SIZE / 2.0)
    ey = float(np.mean(np.abs(np.fft.fft2(ycc[:, :, 0] * win))[hi] ** 2))
    ec = float(np.mean(np.abs(np.fft.fft2(ycc[:, :, 1] * win))[hi] ** 2)
               + np.mean(np.abs(np.fft.fft2(ycc[:, :, 2] * win))[hi] ** 2))
    return ec / ey if ey > 1e-9 else 0.0


def _lap_ratio(gray: np.ndarray) -> float:
    """Laplacian 方差 / 先高斯模糊再 Laplacian 的方差：像素栅格制造窄带高频。"""
    g = gray.astype(np.uint8)
    sharp = float(cv2.Laplacian(g, cv2.CV_32F).var())
    soft = float(cv2.Laplacian(cv2.GaussianBlur(g, (0, 0), 1.4), cv2.CV_32F).var())
    return sharp / soft if soft > 1e-6 else 0.0


def features(frames: list[np.ndarray], cfg: RecaptureConfig | None = None) -> dict:
    """对一批人脸补丁算四个量（取中位数）+ 峰位漂移。"""
    cfg = cfg or RecaptureConfig()
    if not frames:
        return {}
    pairs, chroma, lap, drift = [], [], [], []
    prev: list[tuple[float, float]] | None = None
    for f in frames:
        if f is None or getattr(f, "size", 0) == 0:
            continue
        gray, bgr = _prep(f)
        mag, med = _spectrum(gray)
        pk = _peaks(mag, med, cfg.peak_k)
        pairs.append(_pairs(pk, cfg))
        chroma.append(_chroma_ratio(bgr))
        lap.append(_lap_ratio(gray))
        cur = [(p[0], p[1]) for p in pk[:3]]
        if prev and cur:
            n = min(len(prev), len(cur))
            drift.append(float(np.mean([np.hypot(cur[i][0] - prev[i][0],
                                                 cur[i][1] - prev[i][1])
                                        for i in range(n)])))
        prev = cur
    if not pairs:
        return {}
    out = {
        "pairs": float(np.median(pairs)),
        "chroma": round(float(np.median(chroma)), 4),
        "lap": round(float(np.median(lap)), 3),
        "drift": round(float(np.median(drift)) if drift else 0.0, 3),
        "n": len(pairs),
    }
    return out


def flat_hf_ratio(patch) -> float:
    """脸颊平坦区的**高频能量占比**（原始分辨率，不缩放）。

    这是目前唯一在受控对照里方向稳定的量（2026-12-01 实测，同一张脸）：

        真人直拍（会议链路）  0.242 / 0.320 / 0.293 / 0.243（区间 0.231~0.352）
        手机拍屏经会议        0.389
        数字原图（浏览器）     0.292

    物理上说得通：屏幕像素栅格会给"本来平坦的皮肤"糊上一层高频纹理，而数字图的
    平坦区是真的平。但样本各只有 1 条，所以只作为证据显示、不当判决。
    必须用原始分辨率：摩尔纹周期只有 2~4px，缩到 256 就被抹平了。
    """
    if patch is None or getattr(patch, "size", 0) == 0:
        return float("nan")
    gray = patch if patch.ndim == 2 else cv2.cvtColor(patch[:, :, :3], cv2.COLOR_BGR2GRAY)
    h, w = gray.shape[:2]
    if h < 60 or w < 60:
        return float("nan")
    z = np.concatenate([
        gray[int(0.55 * h):int(0.80 * h), int(0.16 * w):int(0.34 * w)],
        gray[int(0.55 * h):int(0.80 * h), int(0.66 * w):int(0.84 * w)],
    ], axis=1).astype(np.float32)
    if z.size < 128:
        return float("nan")
    win = cv2.createHanningWindow(z.shape[::-1], cv2.CV_32F)
    mag = np.abs(np.fft.fftshift(np.fft.fft2(z * win)))
    yy, xx = np.mgrid[0:z.shape[0], 0:z.shape[1]]
    r = np.hypot(xx - z.shape[1] / 2.0, yy - z.shape[0] / 2.0)
    rmax = min(z.shape) / 2.0
    return float(mag[r > 0.25 * rmax].mean() / max(float(mag.mean()), 1e-9))


def classify_patch(patch, cfg: RecaptureConfig | None = None) -> dict:
    """按平坦区高频占比给两态 + 证据。**只是证据，不是判决**（样本极少）。

    2026-12-01 复核：拿到用户 12 条 R1（对着屏幕拍）后，`screen_hfr=0.37` 不成立——
    真人 L0 的 hfr 实测 **0.249~0.410**（p06 就有 0.410），R1 是 **0.337~0.435**，
    两堆完全重叠。所以 `enabled` 默认仍为 False，**hfr 照算照记**（当证据、当后续标定
    的原始数据），但不允许它把任何人判成"拍到屏幕"。
    """
    cfg = cfg or RecaptureConfig()
    v = flat_hf_ratio(patch)
    if v != v:  # nan
        return {"state": "unknown", "hfr": None, "reasons": ["补丁不可用"]}
    if not cfg.enabled:
        return {"state": "disabled", "hfr": round(v, 4),
                "reasons": ["hfr 仅记录：真人与拍屏的取值重叠，未标定"]}
    if v >= cfg.screen_hfr:
        return {"state": "screen_like", "hfr": round(v, 4),
                "reasons": [f"脸颊平坦区高频占比 {v:.3f} ≥ {cfg.screen_hfr:.2f}"]}
    return {"state": "direct", "hfr": round(v, 4),
            "reasons": [f"脸颊平坦区高频占比 {v:.3f}"]}


def classify(feat: dict | None, cfg: RecaptureConfig | None = None) -> dict:
    """旧接口（成对尖峰那一套）。**实测分不开，默认关闭**，见 RecaptureConfig。

    留在这里的原因是：探针、阈值字段都已就绪，等拿到未压缩的翻拍原始流能直接
    重新标定。调用方必须检查 `cfg.enabled`，别当它已经能用。
    """
    cfg = cfg or RecaptureConfig()
    if not cfg.enabled:
        return {"state": "disabled", "hits": 0, "reasons": ["未标定，默认关闭"]}
    if not feat or feat.get("n", 0) < 2:
        return {"state": "unknown", "hits": 0, "reasons": ["帧数不足"]}
    hits: list[str] = []
    if feat.get("pairs", 0.0) >= cfg.screen_pairs:
        hits.append(f"频域成对尖峰 {feat['pairs']:.0f} 对")
    if feat.get("drift", 0.0) >= cfg.screen_drift:
        hits.append(f"尖峰帧间漂移 {feat['drift']:.1f}px")
    if feat.get("chroma", 0.0) >= 0.55:
        hits.append(f"色度高频比 {feat['chroma']:.2f}")
    if feat.get("lap", 0.0) >= 2.2:
        hits.append(f"Laplacian 尺度比 {feat['lap']:.1f}")
    if len(hits) >= 2:
        state = "screen"
    elif len(hits) == 1:
        state = "unknown"
    else:
        state = "direct"
    return {"state": state, "hits": len(hits), "reasons": hits}
