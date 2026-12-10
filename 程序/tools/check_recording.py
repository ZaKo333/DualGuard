# -*- coding: utf-8 -*-
"""录完自查：不依赖 ffprobe，直接读 mp4 盒子报时长/分辨率/音视频轨道样本数。

用法：
    python 程序\\tools\\check_recording.py                       # 查 _qa\\demo\\recordings 里最新的一个
    python 程序\\tools\\check_recording.py 路径\\xxx.mp4 [更多文件]
    python 程序\\tools\\check_recording.py --all                 # 全部逐个查

判据：视频轨有帧、音频轨样本数 > 0（说明系统声进了第 2 轨）、时长 > 5s。
"""
from __future__ import annotations

import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DIR = ROOT / "_qa" / "demo" / "recordings"


def boxes(buf: bytes, start: int, end: int):
    i = start
    while i + 8 <= end:
        size = struct.unpack(">I", buf[i:i + 4])[0]
        typ = buf[i + 4:i + 8].decode("latin-1")
        hdr = 8
        if size == 1:
            size = struct.unpack(">Q", buf[i + 8:i + 16])[0]
            hdr = 16
        elif size == 0:
            size = end - i
        yield typ, i + hdr, i + size
        i += size


def track_info(buf: bytes, cs: int, ce: int):
    kind = codec = None
    samples = None
    dur = ts = None
    for t, s, e in boxes(buf, cs, ce):
        if t != "mdia":
            continue
        for t2, s2, e2 in boxes(buf, s, e):
            if t2 == "hdlr":
                kind = buf[s2 + 8:s2 + 12].decode("latin-1")
            elif t2 == "mdhd":
                ts, dur = struct.unpack(">II", buf[s2 + 12:s2 + 20])
            elif t2 == "minf":
                for t3, s3, e3 in boxes(buf, s2, e2):
                    if t3 != "stbl":
                        continue
                    for t4, s4, e4 in boxes(buf, s3, e3):
                        if t4 == "stsz":
                            samples = struct.unpack(">I", buf[s4 + 8:s4 + 12])[0]
                        elif t4 == "stsd":
                            codec = buf[s4 + 12:s4 + 16].decode("latin-1", "replace")
    return kind, codec, samples, (dur / ts if ts and dur else None)


def probe(path: Path) -> bool:
    buf = path.read_bytes()
    size_mb = len(buf) / 1024 / 1024
    duration = None
    wh = None
    tracks = []
    for t, s, e in boxes(buf, 0, len(buf)):
        if t != "moov":
            continue
        for t2, s2, e2 in boxes(buf, s, e):
            if t2 == "mvhd":
                ver = buf[s2]
                if ver == 0:
                    ts, dur = struct.unpack(">II", buf[s2 + 12:s2 + 20])
                else:
                    ts, dur = struct.unpack(">IQ", buf[s2 + 20:s2 + 32])
                duration = dur / ts
            elif t2 == "trak":
                tracks.append(track_info(buf, s2, e2))
                for t3, s3, e3 in boxes(buf, s2, e2):
                    if t3 != "tkhd":
                        continue
                    # tkhd 的宽高永远是盒子最后 8 字节（16.16 定点）
                    w, h = struct.unpack(">II", buf[e3 - 8:e3])
                    if w or h:
                        wh = (round(w / 65536), round(h / 65536))
                    break

    video = next((x for x in tracks if x[0] == "vide"), None)
    audio = next((x for x in tracks if x[0] == "soun"), None)

    print(f"{path.name}  {size_mb:.2f} MB  时长 {duration:.2f}s" if duration else f"{path.name}  {size_mb:.2f} MB")
    if wh:
        print(f"  画面 {wh[0]}x{wh[1]}  编码 {video[1]}  帧数 {video[2]}")
    if audio:
        print(f"  音频 {audio[1]}  样本 {audio[2]}  轨长 {audio[3]:.2f}s" if audio[3] else f"  音频 {audio[1]}  样本 {audio[2]}")
    else:
        print("  音频 无（系统声没进第 2 轨）")

    problems = []
    if not video or not video[2]:
        problems.append("视频没有帧")
    if not audio or not audio[2]:
        problems.append("音频轨没有样本（系统声没录进去）")
    if duration is not None and duration < 5:
        problems.append(f"时长只有 {duration:.1f}s，太短")
    if problems:
        print("  [FAIL] " + "；".join(problems))
        return False
    print("  [OK]")
    return True


def main() -> int:
    args = sys.argv[1:]
    if "--all" in args:
        files = sorted(DEFAULT_DIR.glob("*.mp4"), key=lambda p: p.stat().st_mtime)
    elif args:
        files = [Path(a) for a in args]
    else:
        files = sorted(DEFAULT_DIR.glob("*.mp4"), key=lambda p: p.stat().st_mtime)[-1:]
    if not files:
        print(f"没找到 mp4：{DEFAULT_DIR}")
        return 1
    ok = all(probe(f) for f in files if f.exists())
    print("结论：" + ("全部可用" if ok else "有问题，见上面的 FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
