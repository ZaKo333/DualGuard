"""音频证据探针：在会议域真人 vs（手头唯一的）AI 音频上量四个可解释量。

为什么先量再写：上次"相位重建高频比"恒等于 3.13 的教训——不先看分布，
很容易把一个零信息的量写进日志还当真。

四个量（都只看 16k 单声道，因为客户端上传就是这个格式）：
  hf_ratio      4~8k 能量 / 0~4k 能量            —— 高频延展（TTS/变声器常被低通）
  flatness      谱平坦度中位数（1 = 白噪，0 = 纯音）—— 谐波结构是否"太干净"
  jitter        相邻基音周期的相对抖动            —— 真人声带振动有微抖动，声码器偏刚
  phase_coh     相邻帧相位推进的一致性（0~1）      —— 声码器相位常与激励解耦

用法：
    python tools/probe_audio_evidence.py 视频/L0/*.wav out/speech_fake_16k.wav
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SR = 16000
FRAME = 512          # 32ms
HOP = 256            # 16ms


def _read_wav(path: Path) -> np.ndarray:
    import wave

    with wave.open(str(path), "rb") as w:
        sr = w.getframerate()
        ch = w.getnchannels()
        sw = w.getsampwidth()
        raw = w.readframes(w.getnframes())
    if sw != 2:
        raise SystemExit(f"{path.name}: 只支持 16bit，实际 {sw*8}bit")
    x = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    if sr != SR:
        # 线性重采样即可：这里只比相对量，不追求插值精度
        n = int(round(len(x) * SR / sr))
        x = np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32)
    return x


def _frames(x: np.ndarray) -> np.ndarray:
    n = 1 + (len(x) - FRAME) // HOP
    if n <= 0:
        return np.zeros((0, FRAME), dtype=np.float32)
    idx = np.arange(FRAME)[None, :] + HOP * np.arange(n)[:, None]
    return x[idx]


def _band(spec: np.ndarray, lo: int, hi: int) -> float:
    """spec: (帧, 频点)，返回该频带平均能量（已按频点数归一）。"""
    freqs = np.fft.rfftfreq(FRAME, 1.0 / SR)
    m = (freqs >= lo) & (freqs < hi)
    if not m.any():
        return 0.0
    return float((np.abs(spec[:, m]) ** 2).mean())


def _f0(frame: np.ndarray) -> float:
    """自相关基音估计（40~400Hz），返回 0 表示无基音。"""
    f = frame - frame.mean()
    if float(np.sqrt((f ** 2).mean())) < 1e-3:
        return 0.0
    ac = np.correlate(f, f, mode="full")[len(f) - 1:]
    lo, hi = int(SR / 400), int(SR / 40)
    hi = min(hi, len(ac) - 1)
    if hi <= lo:
        return 0.0
    seg = ac[lo:hi]
    lag = lo + int(np.argmax(seg))
    return float(SR / lag) if ac[lag] > 0.3 * ac[0] else 0.0


def analyze(x: np.ndarray) -> dict:
    fr = _frames(x)
    if len(fr) < 8:
        return {}
    win = np.hanning(FRAME).astype(np.float32)
    spec = np.fft.rfft(fr * win, axis=1)

    lo = _band(spec, 0, 4000) + 1e-12
    hi = _band(spec, 4000, 8000)
    hf_ratio = float(hi / lo)

    # 谱平坦度：几何均值 / 算术均值
    mag = np.abs(spec[:, 1:]) + 1e-10
    flat = np.exp(np.log(mag).mean(axis=1)) / mag.mean(axis=1)
    flatness = float(np.median(flat))

    # 基音抖动：只取有声帧
    f0s = np.array([_f0(f) for f in fr], dtype=np.float32)
    voiced = f0s[f0s > 0]
    if len(voiced) >= 4:
        # 相邻帧的差（只比较连续有声段）
        d = np.abs(np.diff(np.log(np.maximum(voiced, 1.0))))
        jitter = float(np.median(d))
    else:
        jitter = float("nan")

    # 相位一致性：相邻帧同频点相位差的圆周一致性
    ph = np.angle(spec)
    dphi = np.angle(np.exp(1j * np.diff(ph, axis=0)))
    # 只看有声频带（200~3400）
    freqs = np.fft.rfftfreq(FRAME, 1.0 / SR)
    m = (freqs >= 200) & (freqs < 3400)
    z = np.exp(1j * dphi[:, m]).mean(axis=1)
    phase_coh = float(np.median(np.abs(z)))

    rms = float(np.sqrt((x ** 2).mean()) + 1e-12)
    return {
        "hf_ratio": round(hf_ratio, 4),
        "flatness": round(flatness, 4),
        "jitter": round(jitter, 4) if jitter == jitter else None,
        "phase_coh": round(phase_coh, 4),
        "rms_dbfs": round(20 * np.log10(rms), 1),
        "seconds": round(len(x) / SR, 1),
    }


def main(argv: list[str]) -> int:
    paths = [Path(a) for a in argv]
    if not paths:
        print(__doc__)
        return 2
    rows = []
    for p in paths:
        if not p.exists():
            print(f"[skip] {p}")
            continue
        rows.append((p.name, analyze(_read_wav(p))))
    keys = ["hf_ratio", "flatness", "jitter", "phase_coh", "rms_dbfs", "seconds"]
    print(f"{'样本':<34}" + "".join(f"{k:>10}" for k in keys))
    for name, r in rows:
        if not r:
            print(f"{name:<34}  (太短)")
            continue
        cells = "".join(f"{(r.get(k) if r.get(k) is not None else float('nan')):>10.4f}" if k != "seconds" else f"{r[k]:>10.1f}" for k in keys)
        print(f"{name:<34}{cells}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
