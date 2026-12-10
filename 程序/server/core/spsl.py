"""频域证据轴：相位谱 + 高频比（SPSL 思路的自研实现）。

为什么单独一路：GenD 看的是"语义像不像生成"，压到 90~160px 会失效；
频域线索（上采样残留、JPEG 块效应、相位结构异常）在低分辨率下仍可能活着。
这一路**不吃权重**，只用可解释的四个统计量，标定后进融合。

设计约束（别破坏）：
1. 只依赖 numpy，单帧 <2ms；不引入新依赖、不进 exe 的模型目录；
2. 任何量都必须是"可解释的物理量"，不许出现黑箱；
3. 标定样本不足时宁可不参与（`SpslConfig.ready=False`），也不许拿先验当结论。
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

# 输入统一缩到 128×128：足够保留 8×8 块效应与上采样条纹，又不让 FFT 变慢。
SIZE = 128


@dataclass
class SpslConfig:
    """权重与门限。系数由 tools/calibrate_spsl.py 在标定集上拟合后写回。"""

    enabled: bool = False
    # 逻辑回归：z = b0 + Σ bi·(fi - mean_i)/std_i
    coef: tuple[float, ...] = ()
    mean: tuple[float, ...] = ()
    std: tuple[float, ...] = ()
    bias: float = 0.0
    ready: bool = False
    note: str = "未标定"

    @classmethod
    def from_dict(cls, d: dict | None) -> "SpslConfig":
        if not isinstance(d, dict):
            return cls()
        return cls(
            enabled=bool(d.get("enabled", False)),
            coef=tuple(float(v) for v in d.get("coef", ())),
            mean=tuple(float(v) for v in d.get("mean", ())),
            std=tuple(float(v) for v in d.get("std", ())),
            bias=float(d.get("bias", 0.0)),
            ready=bool(d.get("ready", False)),
            note=str(d.get("note", "")),
        )


def _prep(patch: np.ndarray) -> np.ndarray:
    """BGR 补丁 → 128×128 灰度 float32（去均值）。"""
    import cv2

    gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY) if patch.ndim == 3 else patch
    gray = cv2.resize(gray, (SIZE, SIZE), interpolation=cv2.INTER_AREA)
    f = gray.astype(np.float32)
    f -= f.mean()
    # Hann 窗压边，避免把补丁边界当成"高频"
    w = np.hanning(SIZE).astype(np.float32)
    return f * np.outer(w, w)


def _hf_lf_ratio(mag: np.ndarray) -> float:
    """高频环带能量 / 低频环带能量（对数）。"""
    h, w = mag.shape
    yy, xx = np.mgrid[0:h, 0:w]
    r = np.hypot(yy - h / 2, xx - w / 2)
    rmax = float(r.max())
    hi = mag[r > 0.35 * rmax].sum()
    lo = mag[r < 0.15 * rmax].sum() + 1e-6
    return float(np.log((hi + 1e-6) / lo))


def _phase_grad(phase: np.ndarray) -> float:
    """相位梯度能量：GAN 上采样常在相位谱留下方向性条纹。"""
    dx = np.diff(phase, axis=1)
    dy = np.diff(phase, axis=0)
    # 相位是环绕量，取"绕回后"的最小差
    dx = np.angle(np.exp(1j * dx))
    dy = np.angle(np.exp(1j * dy))
    return float(np.mean(np.abs(dx)) + np.mean(np.abs(dy)))


def _checker_ratio(mag: np.ndarray) -> float:
    """棋盘纹带能量比：转置卷积/双线性上采样留下的 2×2 周期性伪影。

    位置固定在四对角方向、半径 ≈0.45·r_max（对应 Nyquist/2 的棋盘格频率）。
    **注意**：原版 SPSL 用"相位重建图像的高频比"，但 `|FFT(IFFT(exp(iφ)))|` 恒等于 1，
    那个量数学上是常数（实测 280 帧全部 3.1328），没有任何信息量，已废弃。
    """
    h, w = mag.shape
    yy, xx = np.mgrid[0:h, 0:w]
    cy, cx = h / 2, w / 2
    r = np.hypot(yy - cy, xx - cx)
    rmax = float(r.max())
    band = (r > 0.38 * rmax) & (r < 0.55 * rmax)
    # 四个对角扇区：|dx| 与 |dy| 都足够大（对角线方向）
    diag = (np.abs(xx - cx) > 0.5 * np.abs(yy - cy)) & (np.abs(yy - cy) > 0.5 * np.abs(xx - cx))
    sel = band & diag
    total = mag.sum() + 1e-6
    return float(mag[sel].sum() / total)


def _blockiness(gray: np.ndarray) -> float:
    """8×8 块边界能量 / 块内能量：二次编码的块效应指纹。"""
    g = gray.astype(np.float32)
    gy = np.abs(np.diff(g, axis=0))
    gx = np.abs(np.diff(g, axis=1))
    by = gy[7::8, :].mean() if gy.shape[0] > 8 else 0.0
    bx = gx[:, 7::8].mean() if gx.shape[1] > 8 else 0.0
    inner = (gy.mean() + gx.mean()) / 2 + 1e-6
    return float(((by + bx) / 2) / inner)


FEATURE_NAMES = ("P1_hf_lf", "P2_phase_grad", "P3_checker", "P4_blockiness")


def _band_energy(mag: np.ndarray, lo: float, hi: float) -> float:
    """环带能量（lo/hi 是相对 r_max 的半径）。"""
    h, w = mag.shape
    yy, xx = np.mgrid[0:h, 0:w]
    r = np.hypot(yy - h / 2, xx - w / 2)
    rmax = float(r.max())
    sel = (r > lo * rmax) & (r < hi * rmax)
    return float(mag[sel].sum())


def evidence(patch: np.ndarray) -> dict[str, float]:
    """**整脸生成**证据轴（2026-12-03 加）：色度高频比 + 两个协变量。

    为什么单开一路而不并进 `features()`：这条轴服务的是"整张脸由文生图生成"这种
    语料，和 `score()` 那套（换脸/合成检测的四个量）标定样本完全不同，混在一起
    会互相污染；而且它目前**只做提示、不进融合加权**（见 session.py 的 gen_like）。

    三个量：
    - `chan_hf`：Cb/Cr 的高频能量 ÷ Y 的高频能量。实测生成图偏高（真人 0.116、
      生成 0.160，按 lap_var 分层后 AUC 仍 0.71），且比"全图高频比"更抗清晰度混淆——
      因为清晰度主要抬 Y 的高频，色度高频不跟着涨。
    - `hf_ratio`：Y 通道高频能量占比（协变量，用来看"是不是单纯更清晰"）。
    - `lap_var`：Laplacian 方差（清晰度协变量，必须与 chan_hf 同报）。

    输入 BGR 或灰度，任意尺寸；灰度输入时 `chan_hf` 返回 nan（没有色度就没有这条证据）。
    """
    import cv2

    if patch.ndim == 2:
        return {"chan_hf": float("nan"), "hf_ratio": float("nan"),
                "lap_var": float(np.var(cv2.Laplacian(patch.astype(np.float32), cv2.CV_32F)))}

    bgr = cv2.resize(patch, (SIZE, SIZE), interpolation=cv2.INTER_AREA)
    ycc = cv2.cvtColor(bgr, cv2.COLOR_BGR2YCrCb).astype(np.float32)
    win = np.outer(np.hanning(SIZE), np.hanning(SIZE)).astype(np.float32)

    def band(ch: int) -> float:
        f = ycc[:, :, ch].copy()
        f -= f.mean()
        return _band_energy(np.abs(np.fft.fftshift(np.fft.fft2(f * win))), 0.35, 1.01)

    ey = band(0)
    ec = band(1) + band(2)
    hf_y = _band_energy(np.abs(np.fft.fftshift(np.fft.fft2(
        (ycc[:, :, 0] - ycc[:, :, 0].mean()) * win))), 0.0, 1.01) + 1e-6
    lap = float(np.var(cv2.Laplacian(ycc[:, :, 0], cv2.CV_32F)))
    return {
        "chan_hf": float(ec / (ey + 1e-6)),
        "hf_ratio": float(ey / hf_y),
        "lap_var": lap,
    }



def features(patch: np.ndarray) -> dict[str, float]:
    """四个可解释特征。输入 BGR 或灰度，任意尺寸。"""
    f = _prep(patch)
    spec = np.fft.fftshift(np.fft.fft2(f))
    mag = np.abs(spec)
    phase = np.angle(spec)
    gray = f
    return {
        "P1_hf_lf": _hf_lf_ratio(mag),
        "P2_phase_grad": _phase_grad(phase),
        "P3_checker": _checker_ratio(mag),
        "P4_blockiness": _blockiness(gray),
    }


def score(vec: dict[str, float], cfg: SpslConfig) -> float | None:
    """按标定系数算 p(合成)。未标定 / 系数缺失 / 数值异常时返回 None（不参与融合）。"""
    if not (cfg.enabled and cfg.ready and len(cfg.coef) == len(FEATURE_NAMES)):
        return None
    if not (len(cfg.mean) == len(FEATURE_NAMES) and len(cfg.std) == len(FEATURE_NAMES)):
        return None
    try:
        z = cfg.bias
        for name, c, m, s in zip(FEATURE_NAMES, cfg.coef, cfg.mean, cfg.std):
            v = float(vec[name])
            if not np.isfinite(v):
                return None
            z += c * (v - m) / (s if s > 1e-9 else 1.0)
        return float(1.0 / (1.0 + np.exp(-z)))
    except (KeyError, TypeError, ValueError):
        return None
