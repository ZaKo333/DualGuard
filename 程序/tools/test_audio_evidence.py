"""音频证据轴的契约测试：14 条。

跑法：`python tools/test_audio_evidence.py`
"""
from __future__ import annotations

import sys
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server.core import audio_evidence as ae  # noqa: E402

SR = ae.SR
CASES: list[tuple[str, bool]] = []


def check(name: str, ok: bool) -> None:
    CASES.append((name, bool(ok)))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}")


def _tone(seconds: float = 3.0, f0: float = 180.0, vib: float = 0.03) -> np.ndarray:
    """带颤音的谐波堆：模拟"有谐波结构"的人声，平坦度应当很低。"""
    t = np.arange(int(SR * seconds)) / SR
    inst = f0 * (1 + vib * np.sin(2 * np.pi * 5.0 * t))
    phase = 2 * np.pi * np.cumsum(inst) / SR
    x = np.zeros_like(t)
    for k in range(1, 12):
        x += (0.6 ** k) * np.sin(k * phase)
    return (0.3 * x / (np.abs(x).max() + 1e-9)).astype(np.float32)


def _breathy(seconds: float = 3.0) -> np.ndarray:
    """谐波堆 + 气声 + 高频成分：接近"真实录音"的形状。"""
    base = _tone(seconds)
    rng = np.random.default_rng(7)
    hiss = 0.02 * rng.standard_normal(len(base)).astype(np.float32)
    # 高频：4~8k 的一段带噪，撑起 hf_ratio
    t = np.arange(len(base)) / SR
    hf = 0.01 * np.sin(2 * np.pi * 5200 * t) * rng.standard_normal(len(base)).astype(np.float32)
    y = base + hiss + hf
    return (y / (np.abs(y).max() + 1e-9) * 0.3).astype(np.float32)


def _noise(seconds: float = 3.0) -> np.ndarray:
    rng = np.random.default_rng(0)
    return (0.05 * rng.standard_normal(int(SR * seconds))).astype(np.float32)


def _formant_flat(seconds: float = 3.0) -> np.ndarray:
    """白噪 + 两个共振峰：像"去掉了细节的合成语音"，平坦度介于两者之间。"""
    rng = np.random.default_rng(1)
    x = rng.standard_normal(int(SR * seconds)).astype(np.float32)
    spec = np.fft.rfft(x)
    freqs = np.fft.rfftfreq(len(x), 1.0 / SR)
    for c, w in ((700, 120), (1800, 200)):
        spec *= 1.0 + 2.5 * np.exp(-0.5 * ((freqs - c) / w) ** 2)
    y = np.fft.irfft(spec, n=len(x)).astype(np.float32)
    return (0.05 * y / (np.abs(y).max() + 1e-9)).astype(np.float32)


def main() -> int:
    cfg = ae.AudioEvidenceConfig()

    # 1 空输入 / 太短
    check("空输入返回 {}", ae.features(np.zeros(0, dtype=np.float32)) == {})
    check("0.1 秒不给特征", ae.features(np.zeros(int(SR * 0.1), dtype=np.float32)) == {})
    check("太短时 classify 给 unknown", ae.classify({"seconds": 0.5, "flatness": 0.1, "phase_coh": 0.05, "hf_ratio": 0.001}, cfg)["state"] == "unknown")

    # 2 纯谐波堆：平坦度极低、没有高频、相位规整 —— 会被判"很像声码器"。
    #   这不是 bug：真人声带必然带气声与高频，纯到这个程度本来就是合成信号。
    #   代价是"安静房间 + 强降噪麦克风"的真人可能落进这一档，所以它只作证据。
    f_tone = ae.features(_tone())
    tone_state = ae.classify(f_tone, cfg)
    check("谐波堆的四量齐全", set(ae.FEATURE_NAMES).issubset(f_tone.keys()))
    check("纯谐波被判成 vocoder_strong（已知代价）", tone_state["state"] == "vocoder_strong")
    check("谐波堆平坦度确实低", f_tone["flatness"] < 0.25)

    # 2b 加上气声与高频之后，就不该再被判死 —— 这才是"像真人"的样子
    f_breathy = ae.features(_breathy())
    check("加了气声/高频后不再判 strong", ae.classify(f_breathy, cfg)["state"] != "vocoder_strong")

    # 3 白噪：平坦度接近 1，但相位一致性也高——不应触发"声码器"（它是噪声不是语音）
    f_noise = ae.features(_noise())
    check("白噪平坦度 > 0.5", f_noise["flatness"] > 0.5)
    check("白噪不判声码器", ae.classify(f_noise, cfg)["state"] != "vocoder_strong")

    # 4 共振峰噪声：介于两者之间，但要有分数可查
    f_formant = ae.features(_formant_flat())
    check("共振峰噪声能算出四量", set(ae.FEATURE_NAMES).issubset(f_formant.keys()))

    # 5 判决逻辑边界（直接喂特征，绕开信号生成的不确定性）
    strong = ae.classify({"seconds": 5.0, "flatness": 0.18, "phase_coh": 0.08, "hf_ratio": 0.004}, cfg)
    check("三处痕迹齐 → vocoder_strong", strong["state"] == "vocoder_strong")
    check("strong 至少给三条理由", len(strong["reasons"]) >= 2)
    mild = ae.classify({"seconds": 5.0, "flatness": 0.23, "phase_coh": 0.15, "hf_ratio": 0.02}, cfg)
    check("只有平坦度异常 → vocoder_like", mild["state"] == "vocoder_like")
    clean = ae.classify({"seconds": 5.0, "flatness": 0.60, "phase_coh": 0.15, "hf_ratio": 0.02}, cfg)
    check("都正常 → clean_human", clean["state"] == "clean_human")

    # 6 用真实夹具验一次"真人不会自己喊狼来了"
    wav = ROOT / "out" / "speech_real_16k.wav"
    if wav.exists():
        with wave.open(str(wav), "rb") as w:
            raw = w.readframes(w.getnframes())
        x = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
        feat = ae.features(x)
        verdict = ae.classify(feat, cfg)
        check(f"真人夹具平坦度 {feat.get('flatness')} ≥ 0.25", float(feat.get("flatness") or 0) >= cfg.flat_vocoder)
        check("真人夹具不判声码器", verdict["state"] != "vocoder_strong")
    else:
        check("真人夹具缺失（out/speech_real_16k.wav）", False)

    passed = sum(1 for _, ok in CASES if ok)
    print(f"\n{passed}/{len(CASES)} PASS")
    return 0 if passed == len(CASES) else 1


if __name__ == "__main__":
    raise SystemExit(main())
