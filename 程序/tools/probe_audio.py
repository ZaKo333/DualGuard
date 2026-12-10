"""音频采集自检：枚举设备 + WASAPI loopback 录音 + 可选自环回（放音同时录回环）。

为什么要自环回测试：
    "loopback 能打开并返回数据"并不代表数据是真的——很多机器上会返回全 0。
    自环回 = 自己播 1kHz 正弦波，再从 loopback 录回来，看 1kHz 处有没有能量。
    只有这一条通过，才说明"抓腾讯会议对方声音"这条路真的通。

用法：
    python tools/probe_audio.py                      # 列设备 + 录 3s 现场声
    python tools/probe_audio.py --seconds 5
    python tools/probe_audio.py --self-test          # 放音+录音交叉验证（会响，注意音量）
    python tools/probe_audio.py --device "xxx"       # 指定扬声器名子串
"""

from __future__ import annotations

import argparse
import sys
import threading
import time
from pathlib import Path

import numpy as np

OUT_DIR = Path(__file__).resolve().parent.parent / "out"


def _rms_blocks(x: np.ndarray, sr: int, block_ms: int = 250) -> list[float]:
    n = max(1, sr * block_ms // 1000)
    mono = x.mean(axis=1) if x.ndim > 1 else x
    return [float(np.sqrt(np.mean(mono[i : i + n] ** 2)) + 1e-12) for i in range(0, len(mono) - n + 1, n)]


def _tone_freq(x: np.ndarray, sr: int) -> tuple[float, float]:
    """返回 (主频, 主频能量占比)。用 FFT 找峰，验证回环里是不是自己放的音。"""
    mono = x.mean(axis=1) if x.ndim > 1 else x
    if len(mono) < sr // 4:
        return 0.0, 0.0
    win = np.hanning(len(mono))
    spec = np.abs(np.fft.rfft(mono * win))
    freqs = np.fft.rfftfreq(len(mono), 1 / sr)
    k = int(np.argmax(spec[1:]) + 1)
    band = (freqs > 20)  # 忽略直流
    total = spec[band].sum() + 1e-12
    return float(freqs[k]), float(spec[k] / total)


def list_devices() -> tuple[object, object]:
    import soundcard as sc

    spk = sc.all_speakers()
    mics = sc.all_microphones(include_loopback=True)
    print("=== 扬声器 ===")
    for s in spk:
        print(f"  {s.name}")
    print("=== 麦克风 / 回环 ===")
    for m in mics:
        tag = "[loopback]" if getattr(m, "isloopback", False) else "[mic]     "
        print(f"  {tag} {m.name}")
    return spk, mics


def pick_loopback(mics, name_hint: str):
    cands = [m for m in mics if getattr(m, "isloopback", False)]
    if name_hint:
        cands = [m for m in cands if name_hint.lower() in m.name.lower()]
    if not cands:
        return None
    # 优先 Realtek / 默认设备的回环
    try:
        import soundcard as sc

        default_spk = sc.default_speaker()
        if default_spk is not None:
            for m in cands:
                if default_spk.name in m.name or m.name.startswith(default_spk.name):
                    return m
    except Exception:
        pass
    return cands[0]


def record(dev, seconds: float, sr: int = 48000) -> np.ndarray:
    n = int(sr * seconds)
    with dev.recorder(samplerate=sr, channels=2) as rec:
        return rec.record(numframes=n)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=3.0)
    ap.add_argument("--device", default="", help="扬声器/回环设备名子串")
    ap.add_argument("--self-test", action="store_true", help="播 1kHz 正弦并从 loopback 录回")
    ap.add_argument("--tone-freq", type=float, default=1000.0)
    args = ap.parse_args()

    try:
        import soundcard as sc  # noqa: F401
    except Exception as e:  # noqa: BLE001
        print(f"[FAIL] soundcard 不可用：{e}")
        return 2

    spk, mics = list_devices()
    dev = pick_loopback(mics, args.device)
    if dev is None:
        print("[FAIL] 没找到 loopback 设备")
        return 2
    print(f"\n使用设备：{dev.name}")

    OUT_DIR.mkdir(parents=True, exist_ok=True)

    if args.self_test:
        import soundcard as sc

        sr = 48000
        dur = 2.0
        t = np.arange(int(sr * dur)) / sr
        tone = (0.25 * np.sin(2 * np.pi * args.tone_freq * t)).astype(np.float32)
        stereo = np.stack([tone, tone], axis=1)
        speaker = sc.default_speaker()
        if speaker is None:
            print("[FAIL] 没有默认扬声器，无法自环回")
            return 2
        print(f"播放 {args.tone_freq:.0f}Hz {dur:.1f}s 到：{speaker.name}")

        def play():
            time.sleep(0.2)
            speaker.play(stereo, samplerate=sr)

        th = threading.Thread(target=play, daemon=True)
        th.start()
        audio = record(dev, dur + 0.5, sr)
        th.join(timeout=5)

        wav = OUT_DIR / "probe_selftest_loopback.wav"
        from scipy.io import wavfile

        wavfile.write(wav, sr, (np.clip(audio, -1, 1) * 32767).astype(np.int16))
        blocks = _rms_blocks(audio, sr)
        f, ratio = _tone_freq(audio, sr)
        peak = float(np.max(np.abs(audio)))
        print(f"回环录音：{len(audio)/sr:.2f}s peak={peak:.4f}  主频={f:.1f}Hz 占比={ratio:.2%}")
        print(f"250ms RMS 序列：{['%.4f' % b for b in blocks[:10]]}")
        ok = peak > 1e-3 and abs(f - args.tone_freq) < 30 and ratio > 0.05
        print(f"[{'PASS' if ok else 'FAIL'}] 自环回验证 —— {'采集链路可用' if ok else '采到了但不像自己放的音/或全零'}")
        print(f"wav = {wav}")
        return 0 if ok else 1

    audio = record(dev, args.seconds)
    sr = 48000
    from scipy.io import wavfile

    wav = OUT_DIR / "probe_loopback.wav"
    wavfile.write(wav, sr, (np.clip(audio, -1, 1) * 32767).astype(np.int16))
    blocks = _rms_blocks(audio, sr)
    peak = float(np.max(np.abs(audio)))
    print(f"\n录音 {len(audio)/sr:.2f}s  peak={peak:.5f}  blocks={len(blocks)}")
    print(f"250ms RMS：{['%.5f' % b for b in blocks[:16]]}")
    if peak < 1e-4:
        print("[WARN] 全程近乎静音 —— 系统当前没有声音播放，或该设备的 loopback 不通")
    else:
        print("[OK] 采到有效信号")
    print(f"wav = {wav}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
