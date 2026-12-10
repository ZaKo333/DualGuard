"""探针：麦克风 → Silero VAD → SenseVoice，看这条链路在现场到底行不行。

用法：
    python tools\probe_mic_asr.py --seconds 20
    python tools\probe_mic_asr.py --seconds 20 --device 1 --min-silence 1.0
    python tools\probe_mic_asr.py --seconds 10 --no-asr          # 只验 VAD 切句
    python tools\probe_mic_asr.py --seconds 30 --save-dir out\mic_takes

打印每句话的：出现时刻、语音时长、峰值电平、ASR 耗时、识别文本。
最后给一段统计，用来定 VAD 参数（这是 2号 要我回答"VAD 多灵敏"的实测依据）。
"""

from __future__ import annotations

import argparse
import sys
import threading
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.core.asr_sensevoice import AsrNotReady, SenseVoiceAsr   # noqa: E402
from server.core.mic_vad import MicConfig, MicVad, list_input_devices  # noqa: E402


def save_wav(path: Path, pcm, sr: int = 16000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.astype("<i2").tobytes())


def main() -> int:
    ap = argparse.ArgumentParser(description="麦克风 + VAD + SenseVoice 探针")
    ap.add_argument("--seconds", type=float, default=20.0, help="录多久")
    ap.add_argument("--device", default=None, help="麦克风序号或 id（不填用默认）")
    ap.add_argument("--threshold", type=float, default=0.5, help="Silero 语音概率门限")
    ap.add_argument("--min-silence", type=float, default=0.8, help="句尾静音多久算说完")
    ap.add_argument("--min-speech", type=float, default=0.25, help="最短语音时长")
    ap.add_argument("--recheck", action="store_true", help="接上语音鉴真链路（P2）")
    ap.add_argument("--no-asr", action="store_true", help="只测 VAD，不加载 ASR")
    ap.add_argument("--save-dir", default="", help="把每句话存成 wav（方便事后抽查）")
    args = ap.parse_args()

    print("=== 输入设备 ===")
    for i, (dev_id, name) in enumerate(list_input_devices()):
        print(f"  [{i}] {name}")
        print(f"      id={dev_id}")

    device = args.device
    if isinstance(device, str) and device.isdigit():
        device = int(device)

    cfg = MicConfig(device=device, threshold=args.threshold,
                    min_silence_s=args.min_silence, min_speech_s=args.min_speech)
    try:
        vad = MicVad(cfg)
    except FileNotFoundError as exc:
        print(f"\n[FAIL] {exc}")
        return 2

    asr = None
    if not args.no_asr:
        asr = SenseVoiceAsr()
        if not asr.ready:
            try:
                asr._ensure()
            except AsrNotReady as exc:
                print(f"\n[WARN] ASR 不可用，退化成只做 VAD：\n{exc}")
                asr = None
        if asr is not None:
            t0 = time.monotonic()
            asr.warmup()
            print(f"\nASR 就绪：加载 {asr.load_ms:.0f}ms（含 warmup {1000 * (time.monotonic() - t0):.0f}ms）")

    print(f"\n开始监听 {args.seconds:.0f}s（Ctrl+C 提前结束）…\n")
    t_start = time.monotonic()
    t_end = t_start + args.seconds
    asr_ms: list[float] = []
    take = 0

    listener = None
    if args.recheck:
        try:
            from server.api.main import make_audio_rechecker
            from server.core.pet_listener import PetListener

            rk = make_audio_rechecker()
            if rk is None:
                print("[WARN] 音频复核器不可用，跳过鉴真；只做 VAD+ASR")
            else:
                listener = PetListener(rk, on_event=lambda ev: print(
                    f"    → {ev.status:9s} [{ev.message_level:6s}] {ev.message}"
                    + (f"  p={ev.evidence['voice_p']:.2f}" if 'voice_p' in ev.evidence else ""),
                    flush=True))
                print("[p2] 语音鉴真链路已接入（说完一句后等 4~6 秒出结论）")

                def _poll_loop(stop_at: float) -> None:
                    while time.monotonic() < stop_at:
                        try:
                            listener.poll()
                        except Exception:                        # noqa: BLE001
                            pass
                        time.sleep(0.3)

                threading.Thread(target=_poll_loop, args=(t_end + 1.0,), daemon=True).start()
        except Exception as exc:                                 # noqa: BLE001
            print(f"[WARN] 接入鉴真失败（{type(exc).__name__}: {exc}），只做 VAD+ASR")

    def on_utt(utt) -> None:
        nonlocal take
        take += 1
        text, ms = "", 0.0
        if asr is not None:
            try:
                text, ms = asr.transcribe(utt.pcm)
                asr_ms.append(ms)
            except Exception as exc:                        # noqa: BLE001
                text = f"<ASR 失败 {exc}>"
        utt.text, utt.asr_ms = text, ms
        if args.save_dir:
            save_wav(Path(args.save_dir) / f"take{take:03d}.wav", utt.pcm)
        print(f"[{utt.t_end:6.2f}s] 话 {utt.speech_s:4.2f}s {utt.rms_dbfs:6.1f}dBFS "
              f"ASR {ms:5.0f}ms  «{text}»")
        if listener is not None:
            listener.note_utterance(utt, text=text)

    try:
        vad.stream(on_utt, stop=lambda: time.monotonic() >= t_end,
                   on_block=lambda n, t, lvl: (n % 50 == 0) and print(f"  … 已录 {t:.0f}s  电平 {lvl:.1f}dBFS", flush=True))
    except KeyboardInterrupt:
        print("\n[中断]")
    except Exception as exc:                                # noqa: BLE001
        print(f"\n[FAIL] 采集失败：{type(exc).__name__}: {exc}")
        return 3

    s = vad.stats
    print("\n=== 统计 ===")
    print(f"  采集块 {s['blocks']} · 有声块 {s['voiced_blocks']} "
          f"({100.0 * s['voiced_blocks'] / max(1, s['blocks']):.0f}%)")
    print(f"  切出 {s['utterances']} 句 · 电平过低丢弃 {s['skipped_quiet']} 段")
    if asr_ms:
        asr_ms.sort()
        print(f"  ASR 耗时 中位 {asr_ms[len(asr_ms) // 2]:.0f}ms / 最大 {asr_ms[-1]:.0f}ms")
    if s["utterances"] == 0:
        print("  [WARN] 一句都没切出来：检查麦克风是否被别的程序独占、或 --threshold 太高")
    return 0


if __name__ == "__main__":
    sys.exit(main())
