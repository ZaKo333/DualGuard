"""放一段测试音：用来验证回环采集链路是通的。

以前每次验证音频都得现场写一段 inline 脚本，写多了容易把 `python -c` 的引号搞错，
干脆落成工具。默认 440Hz、-10dBFS、6 秒。

    python tools\\play_tone.py                    # 440Hz 3 秒
    python tools\\play_tone.py --freq 1000 --secs 5 --amp 0.3
    python tools\\play_tone.py --wav out\\speech_real_16k.wav   # 放一个现成文件
"""

from __future__ import annotations

import argparse
import sys
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

SR = 16000


def main() -> int:
    ap = argparse.ArgumentParser(description="播放测试音/现成 wav 到默认扬声器")
    ap.add_argument("--freq", type=float, default=440.0)
    ap.add_argument("--secs", type=float, default=3.0)
    ap.add_argument("--amp", type=float, default=0.3)
    ap.add_argument("--wav", type=Path, default=None)
    ap.add_argument("--device", default="", help="扬声器名片段，留空=默认")
    args = ap.parse_args()

    import soundcard as sc

    if args.wav is not None:
        with wave.open(str(args.wav), "rb") as w:
            if w.getsampwidth() != 2:
                raise SystemExit("[FAIL] 只支持 16bit PCM wav")
            sr = w.getframerate()
            ch = w.getnchannels()
            pcm = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768.0
        if ch > 1:
            pcm = pcm.reshape(-1, ch).mean(axis=1)
        data, sr = pcm, sr
    else:
        sr = SR
        t = np.arange(int(sr * args.secs)) / sr
        data = (args.amp * np.sin(2 * np.pi * args.freq * t)).astype(np.float32)

    spk = sc.default_speaker() if not args.device else sc.get_speaker(args.device)
    print(f"播放到 {spk.name}：{len(data) / sr:.2f}s @ {sr}Hz")
    with spk.player(samplerate=sr, channels=1) as player:
        player.play(data)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
