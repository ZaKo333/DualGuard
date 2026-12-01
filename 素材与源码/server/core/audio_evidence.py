"""音频证据轴：从波形本身量"像不像声码器/变声器"，不依赖任何训练权重。

为什么不用 tropa 一个分数定生死
--------------------------------
2026-12-01 在 7 条会议域真人录音（34 个 4.04s 窗）上实测：tropa 的真人分布是**双峰**的
（低档中位 0.076，但 32% 的窗落在 ≥0.9，档内中位 0.990）。也就是说这个模型在我们这条
"AAC/H.264 会议音频 + 系统回环"的链路上，本来就把真人判成 AI —— 单一阈值救不回来，
只能靠"两路证据 + 保守规则"。

这里量的是**合成语音的物理痕迹**，不看语义、不需要训练：

  flatness   谱平坦度（几何均值/算术均值）。人声有清晰谐波结构（低），
             声码器/拼接合成在帧间被平滑成宽带（高）——注意：无底噪的干净录音也低，
             所以它主要区分"干净度+谐波结构"，不是纯粹的真伪量。
  phase_coh  相邻帧相位推进的圆周一致性。声码器的相位常与激励解耦，一致性偏低。
  hf_ratio   4~8kHz 能量 / 0~4kHz 能量。TTS 语料常被低通或重采样到 16k，
             8kHz 附近能量明显偏低。
  jitter     相邻基音周期的相对抖动（对数差中位数）。真人声带振动有微抖动。

标定数据（2026-12-01，本机可复现：`tools/probe_audio_evidence.py`）
  真人会议域（视频/L0 七条，142s 各一条）: flatness 0.294 ~ 0.686, phase_coh 0.11 ~ 0.20
  合成语音（Windows SAPI 两种声库 8 条 + 手头唯一一条 speech_fake）:
      flatness 0.140 ~ 0.214, phase_coh 0.083 ~ 0.109
  在此数据上 `flatness < 0.25` 可分：0/7 误报，9/9 命中。

**必须写明的边界**
  - SAPI 是共振峰/拼接合成，比 RVC/GPT-SoVITS 更容易被这组特征抓住；等隔壁的真·变声
    样本到位要重标（可能阈值会变，也可能需要加特征）。
  - 干净麦克风 + 安静房间的真人会落进"vocoder_like"区（低底噪 → flatness 低），
    所以本模块只输出**证据**，不单独定罪，融合层给它的权重必须小。
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

SR = 16000
FRAME = 512          # 32ms
HOP = 256            # 16ms
FEATURE_NAMES = ("flatness", "phase_coh", "hf_ratio", "jitter")


@dataclass
class AudioEvidenceConfig:
    """阈值来自 `tools/probe_audio_evidence.py` 的实测，改之前先重跑那个脚本。"""

    enabled: bool = True
    flat_vocoder: float = 0.25      # flatness 低于此值 → 像声码器
    flat_strong: float = 0.20       # 再低一档 → "很像"
    phase_vocoder: float = 0.11     # phase_coh 低于此值 → 相位解耦
    hf_low: float = 0.010           # 4~8k 占比低于此值 → 高频被低通
    min_seconds: float = 2.0        # 太短不给结论（一两个音的统计不可信）


def _frames(x: np.ndarray) -> np.ndarray:
    n = 1 + (len(x) - FRAME) // HOP
    if n <= 0:
        return np.zeros((0, FRAME), dtype=np.float32)
    idx = np.arange(FRAME)[None, :] + HOP * np.arange(n)[:, None]
    return x[idx]


def _band_energy(spec: np.ndarray, lo: int, hi: int) -> float:
    freqs = np.fft.rfftfreq(FRAME, 1.0 / SR)
    m = (freqs >= lo) & (freqs < hi)
    if not m.any():
        return 0.0
    return float((np.abs(spec[:, m]) ** 2).mean())


def _f0(frame: np.ndarray) -> float:
    f = frame - frame.mean()
    if float(np.sqrt((f ** 2).mean())) < 1e-3:
        return 0.0
    ac = np.correlate(f, f, mode="full")[len(f) - 1:]
    lo, hi = int(SR / 400), min(int(SR / 40), len(ac) - 1)
    if hi <= lo:
        return 0.0
    lag = lo + int(np.argmax(ac[lo:hi]))
    return float(SR / lag) if ac[lag] > 0.3 * ac[0] else 0.0


def features(x: np.ndarray) -> dict:
    """对一段 16k 单声道 PCM（float32，[-1,1]）算四个量；太短返回 {}。"""
    if x is None or len(x) < int(SR * 0.3):
        return {}
    fr = _frames(np.asarray(x, dtype=np.float32))
    if len(fr) < 8:
        return {}
    win = np.hanning(FRAME).astype(np.float32)
    spec = np.fft.rfft(fr * win, axis=1)

    mag = np.abs(spec[:, 1:]) + 1e-10
    flat = np.exp(np.log(mag).mean(axis=1)) / mag.mean(axis=1)

    ph = np.angle(spec)
    dphi = np.angle(np.exp(1j * np.diff(ph, axis=0)))
    freqs = np.fft.rfftfreq(FRAME, 1.0 / SR)
    band = (freqs >= 200) & (freqs < 3400)
    z = np.exp(1j * dphi[:, band]).mean(axis=1)

    f0s = np.array([_f0(f) for f in fr], dtype=np.float32)
    voiced = f0s[f0s > 0]
    jitter = float("nan")
    if len(voiced) >= 4:
        jitter = float(np.median(np.abs(np.diff(np.log(np.maximum(voiced, 1.0))))))

    lo_e = _band_energy(spec, 0, 4000) + 1e-12
    hi_e = _band_energy(spec, 4000, 8000)
    return {
        "flatness": round(float(np.median(flat)), 4),
        "phase_coh": round(float(np.median(np.abs(z))), 4),
        "hf_ratio": round(float(hi_e / lo_e), 4),
        "jitter": None if jitter != jitter else round(jitter, 4),
        "seconds": round(len(x) / SR, 2),
    }


def classify(feat: dict, cfg: AudioEvidenceConfig | None = None) -> dict:
    """把四个量折成"证据等级"，不做最终定罪。

    返回 `state`：
      - `vocoder_strong`  多个痕迹同时出现（flat 很低 + 相位低 / 高频低）
      - `vocoder_like`    只有平坦度异常
      - `clean_human`     像正常录音
      - `unknown`         样本太短或量不出来
    """
    cfg = cfg or AudioEvidenceConfig()
    if not cfg.enabled or not feat:
        return {"state": "unknown", "reasons": ["没有可用音频"], "features": feat or {}}
    if float(feat.get("seconds") or 0) < cfg.min_seconds:
        return {"state": "unknown", "reasons": [f"音频太短（{feat.get('seconds')}s）"], "features": feat}

    flat = float(feat["flatness"])
    phase = float(feat["phase_coh"])
    hf = float(feat["hf_ratio"])
    reasons: list[str] = []
    hits = 0

    if flat < cfg.flat_strong:
        reasons.append(f"谱平坦度 {flat:.3f} 极低（<{cfg.flat_strong}）：谐波结构被削平")
        hits += 2
    elif flat < cfg.flat_vocoder:
        reasons.append(f"谱平坦度 {flat:.3f} 偏低（<{cfg.flat_vocoder}）")
        hits += 1
    if phase < cfg.phase_vocoder:
        reasons.append(f"相位一致性 {phase:.3f}（<{cfg.phase_vocoder}）：相位与激励解耦")
        hits += 1
    if hf < cfg.hf_low:
        reasons.append(f"4~8kHz 能量占比 {hf:.4f}（<{cfg.hf_low}）：高频被低通")
        hits += 1

    if hits >= 3:
        state = "vocoder_strong"
    elif hits >= 1:
        state = "vocoder_like"
    else:
        state = "clean_human"
        reasons.append(f"平坦度 {flat:.3f} / 相位 {phase:.3f} 均在人声范围")
    return {"state": state, "score_hits": hits, "reasons": reasons, "features": feat}
