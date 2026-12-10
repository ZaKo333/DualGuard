"""MicVad 切句的确定性测试（不需要麦克风、不需要人说话）。

做法：把 `out/speech_real_16k.wav`（真人 5.12s）嵌进静音里，按 20ms 一块喂进 `tick()`，
断言切出来的句数、时长区间、电平；再喂纯静音和纯正弦，断言**不切**——后者证明
Silero 不是"见响就切"，只有像语音才触发。

`_is_virtual` 也一起测：本机默认麦克风是个 Steam 虚拟设备（采出来 -180dBFS），
选设备时跳过它这事必须有回归，否则桌宠会"永远听不见"。
"""

from __future__ import annotations

import sys
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

from server.core.mic_vad import (  # noqa: E402
    SR, MicConfig, MicVad, Utterance, _is_virtual, dbfs, peak_dbfs,
)

SPEECH = Path("out/speech_real_16k.wav")
CASES: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    CASES.append((name, ok))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" —— {detail}" if detail else ""))


def load_speech() -> np.ndarray:
    with wave.open(str(SPEECH), "rb") as w:
        assert w.getframerate() == SR, w.getframerate()
        return np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768.0


def feed(vad: MicVad, seq: np.ndarray) -> list[Utterance]:
    out: list[Utterance] = []
    block = int(SR * 0.02)
    for i in range(0, len(seq), block):
        out.extend(vad.tick(seq[i:i + block]))
    return out


def main() -> int:
    if not SPEECH.exists():
        print(f"[FAIL] 缺夹具 {SPEECH}")
        return 2
    speech = load_speech()

    print("== 1. 真人语音 + 前后静音 → 应切出 1 句 ==")
    seq = np.concatenate([np.zeros(SR, np.float32), speech, np.zeros(int(SR * 1.2), np.float32)])
    utts = feed(MicVad(MicConfig()), seq)
    check("切出 1 句", len(utts) == 1, f"实际 {len(utts)}")
    if utts:
        u = utts[0]
        check("时长 0.5~5.5s", 0.5 <= u.duration_s <= 5.5, f"{u.duration_s:.2f}s")
        check("RMS 电平 > -50dBFS", u.rms_dbfs > -50, f"{u.rms_dbfs}dBFS")
        check("时间戳递增", u.t_end > u.t_start >= 0, f"{u.t_start}→{u.t_end}")
        check("pcm 是 int16", u.pcm.dtype == np.int16, str(u.pcm.dtype))
        check("duration_s 与 pcm 一致",
              abs(u.duration_s - u.pcm.size / SR) < 1e-9, f"{u.duration_s}")

    print("\n== 2. 纯静音 3s → 不切 ==")
    quiet = feed(MicVad(MicConfig()), np.zeros(SR * 3, np.float32))
    check("0 句", len(quiet) == 0, f"实际 {len(quiet)}")

    print("\n== 3. 纯正弦 1.2s（不是语音）→ 不切 ==")
    t = np.arange(int(SR * 1.2)) / SR
    tone = (0.25 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
    noise_utt = feed(MicVad(MicConfig()),
                     np.concatenate([np.zeros(int(SR * 0.4), np.float32), tone,
                                     np.zeros(int(SR * 0.9), np.float32)]))
    check("0 句（Silero 只认语音）", len(noise_utt) == 0, f"实际 {len(noise_utt)}")

    print("\n== 4. 虚拟设备判定 ==")
    check("Steam Streaming Microphone 判虚拟",
          _is_virtual("麦克风 (Steam Streaming Microphone)"), "必须跳过")
    check("Realtek 阵列不判虚拟",
          not _is_virtual("麦克风阵列 (2- Realtek(R) Audio)"), "应被选中")
    check("VB-Audio 判虚拟", _is_virtual("CABLE Output (VB-Audio Virtual Cable)"))
    check("Voicemeeter 判虚拟", _is_virtual("VoiceMeeter Output"))

    print("\n== 5. 电平函数 ==")
    sil = np.zeros(1600, dtype=np.int16)
    check("静音 RMS = -120", dbfs(sil) == -120.0, str(dbfs(sil)))
    full = np.full(1600, 32767, dtype=np.int16)
    check("满幅 RMS ≈ 0dBFS", abs(dbfs(full)) < 0.1, str(dbfs(full)))
    check("满幅 peak ≈ 0dBFS", abs(peak_dbfs(full)) < 0.1, str(peak_dbfs(full)))
    half = np.full(1600, 16384, dtype=np.int16)
    check("半幅 RMS ≈ -6dBFS", abs(dbfs(half) + 6.02) < 0.2, str(dbfs(half)))

    passed = sum(1 for _, ok in CASES if ok)
    print(f"\n=== {passed}/{len(CASES)} 通过 ===")
    return 0 if passed == len(CASES) else 1


if __name__ == "__main__":
    sys.exit(main())
