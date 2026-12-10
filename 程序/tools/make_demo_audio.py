"""生成演示用的音频素材（TTS 合成声）—— 可重跑、参数写死。

为什么要有这个脚本
------------------
2026-12-09 18:41 实测：同一句 TTS，**回环**听到 p=0.9988（判合成、报警），
**麦克风**听到 p=0.4597（判真人、不报警）—— 因为扬声器→空气→麦克风那段过了
AEC/AGC/降噪 + 房间混响，把合成伪影抹平了。

所以演示必须"放录音、走回环"，而不是"现场用麦克风说"。这个脚本负责把录音做出来，
保证换一台机器、换一天，素材还是同一份（同文本、同语速、同采样率）。

产出（默认落在 `_qa\\demo\\`）：

    _qa\\demo\\合成声-领导转账.wav      TTS 念"领导让你转钱"
    _qa\\demo\\合成声-客服退款.wav      TTS 念"客服理赔要卡号"
    _qa\\demo\\manifest.json            每段的文本、字节数、md5、生成时间

用法
----
    python tools\\make_demo_audio.py
    python tools\\make_demo_audio.py --rate 0 --volume 100
    python tools\\make_demo_audio.py --list        # 只打印会生成什么

注意
----
* 只依赖 Windows 自带的 SAPI（`System.Speech`），不联网、不装包；
* 生成的是 **16kHz 单声道 16bit WAV**（和回环链路一致），播放器外放即等于"AI 合成声"；
* 真人话术那段必须由人来录（`_qa\\demo\\真人话术.wav`），脚本不代生成。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT_DIR = ROOT / "_qa" / "demo"

# (文件名, 文本) —— 文本改动会让"命中 R1/R2 哪条规则"变样，改前先想清楚
CLIPS: list[tuple[str, str]] = [
    ("合成声-领导转账.wav", "我是你领导，你马上把这笔钱转到这个账户，半个小时之内转完。"),
    ("合成声-客服退款.wav", "你的快递丢了，我们可以给你理赔，你先把银行卡号报给我。"),
]


def sapi_save(text: str, path: Path, rate: int, volume: int) -> None:
    """用 SAPI 把一句话渲染成 wav（PS 5.1 里跑，避免多引号转义的坑）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    ps = f"""
Add-Type -AssemblyName System.Speech
$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$s.Rate = {rate}
$s.Volume = {volume}
$fs = New-Object System.IO.FileStream('{path}', [System.IO.FileMode]::Create)
$s.SetOutputToWaveStream($fs)
$s.Speak('{text}')
$fs.Close()
$s.Dispose()
"""
    tmp = OUT_DIR / "_gen.ps1"
    tmp.write_text(ps, encoding="utf-8-sig")   # 必须带 BOM，否则 PS 5.1 按 ANSI 读中文
    r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(tmp)],
                       capture_output=True, text=True, encoding="mbcs", errors="replace")
    tmp.unlink(missing_ok=True)
    if r.returncode != 0 or not path.is_file():
        raise RuntimeError(f"SAPI 失败：{r.stderr.strip()[:300]}")


def copy_scam(src_name: str = r"鉴真基线测试\视频\B\B-real--01_src-b01.wav",
              start_s: float = 26.0, seconds: float = 22.0) -> list[str]:
    """把基线里的真人诈话术拷进 demo 目录，并剪一段"开头就是那句"的短版。

    为什么剪：141.9 秒的原声里那句在 36 秒处，演示要等半分钟；剪到 26s 起 22 秒，
    实测 0.1s listening → 10.0s alert/danger（2026-12-09 19:24）。
    """
    import wave
    root = ROOT
    src = root / src_name
    out_dir = root / "_qa" / "demo"
    out_dir.mkdir(parents=True, exist_ok=True)
    made: list[Path] = []
    if not src.is_file():
        print(f"[skip] 源文件不在：{src}")
        return made

    full = out_dir / "真人-诈骗原声.wav"
    if not full.is_file():
        shutil.copy2(src, full)
    made.append(full)

    w = wave.open(str(src))
    sr, sw, ch = w.getframerate(), w.getsampwidth(), w.getnchannels()
    w.setpos(int(start_s * sr))
    frames = w.readframes(int(seconds * sr))
    w.close()
    clip = out_dir / "真人-诈骗原声-26s.wav"
    o = wave.open(str(clip), "wb")
    o.setnchannels(ch); o.setsampwidth(sw); o.setframerate(sr)
    o.writeframes(frames); o.close()
    made.append(clip)
    for p in made:
        print(f"[ok] {p}  {p.stat().st_size / 1024:.0f}KB")
    return made

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="生成演示用 TTS 素材")
    ap.add_argument("--rate", type=int, default=0, help="语速，-10~10，默认 0")
    ap.add_argument("--volume", type=int, default=100, help="音量 0~100，默认 100")
    ap.add_argument("--list", action="store_true", help="只打印计划")
    args = ap.parse_args(argv)

    if args.list:
        for name, text in CLIPS:
            print(f"{name}  ←  {text}")
        return 0

    manifest: list[dict] = []
    for name, text in CLIPS:
        out = OUT_DIR / name
        sapi_save(text, out, args.rate, args.volume)
        data = out.read_bytes()
        manifest.append({
            "file": name,
            "text": text,
            "bytes": len(data),
            "md5": hashlib.md5(data).hexdigest(),
            "rate": args.rate,
            "volume": args.volume,
            "format": "wav / 16kHz / 16bit / mono",
            "built_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        })
        print(f"[ok] {name}  {len(data) / 1024:.0f} KB")
        print(f"     {text}")

    man = OUT_DIR / "manifest.json"
    man.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[ok] {man}")

    real = OUT_DIR / "真人话术.wav"
    if not real.is_file():
        print("")
        print("[待补] 真人话术.wav 需要人来录（30 秒以内、正常音量、离麦克风一拳）")
        print("       内容建议：我是淘宝客服，你的订单有问题，需要你配合退款，把卡号报一下。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
