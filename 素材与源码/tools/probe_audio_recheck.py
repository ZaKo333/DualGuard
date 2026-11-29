"""音频复核端到端探针：把一段 16k 单声道 wav 按实时节奏塞进 WS，看服务端有没有出音频分。

为什么要按实时节奏发：音频复核器是"攒够 4.04s 才推理一次"的设计，如果一股脑把
5 秒音频倒进去，`interval_s` / `min_new_s` 这些节流条件根本没机会生效，测出来的
行为和你线上跑的不是同一个东西。

用法：
    python tools/probe_audio_recheck.py --wav out/speech_fake_16k.wav --seconds 14
    python tools/probe_audio_recheck.py --wav out/speech_real_16k.wav --seconds 14 --expect human
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import wave
from pathlib import Path

import websockets

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from shared.protocol import AUDIO_CHUNK_SAMPLES, HEADER, Frame, MsgType  # noqa: E402


def read_wav(path: Path) -> bytes:
    with wave.open(str(path), "rb") as w:
        if w.getnchannels() != 1 or w.getsampwidth() != 2 or w.getframerate() != 16000:
            raise SystemExit(f"{path} 不是 16k/16bit/单声道，先用 tools 转一下")
        return w.readframes(w.getnframes())


async def run(url: str, pcm: bytes, seconds: float, every: float, expect: str) -> int:
    chunk_bytes = AUDIO_CHUNK_SAMPLES * 2
    chunks = [pcm[i:i + chunk_bytes] for i in range(0, len(pcm), chunk_bytes)]
    chunks = [c for c in chunks if len(c) == chunk_bytes]
    if not chunks:
        raise SystemExit("wav 太短，凑不出一个 250ms 块")

    seq = 0
    seen: dict = {}
    last_p = None
    async with websockets.connect(url, max_size=4 << 20) as ws:
        hello = json.loads(await ws.recv())
        print(f"hello: face={hello.get('face_backend')} "
              f"recheck={hello.get('recheck_backend')} "
              f"audio_recheck={hello.get('audio_recheck_backend')}")

        cfg = Frame(MsgType.CONFIG, 0, 0, {"fps": 0, "audio_sr": 16000}, b"")
        await ws.send(cfg.to_bytes())

        t0 = asyncio.get_running_loop().time()
        i = 0
        replies = 0
        while asyncio.get_running_loop().time() - t0 < seconds:
            payload = chunks[i % len(chunks)]
            i += 1
            seq += 1
            frm = Frame(MsgType.AUDIO_PCM16, seq, int((asyncio.get_running_loop().time() - t0) * 1000),
                        {"sr": 16000}, payload)
            await ws.send(frm.to_bytes())
            await asyncio.sleep(every)

            # 顺手把回包读掉（不读会把缓冲塞满）
            try:
                while True:
                    msg = await asyncio.wait_for(ws.recv(), timeout=0.001)
                    obj = json.loads(msg)
                    replies += 1
                    a = obj.get("audio") or {}
                    rk = a.get("recheck")
                    if rk:
                        p = rk.get("p_fake")
                        if p != last_p:
                            last_p = p
                            print(f"  t={obj.get('t_ms', 0) / 1000:5.1f}s 音频复核 "
                                  f"p={p} verdict={rk.get('verdict')} "
                                  f"windows={rk.get('windows')} "
                                  f"{(rk.get('latency_ms') or 0) / 1000:.1f}s {rk.get('note')}")
                    fused = obj.get("fused") or {}
                    if fused:
                        seen["fused"] = fused
                        # 音频分以复核结论为准：轻量通道的 p_fake 本来就是 None
                        seen["audio_p"] = (a.get("recheck") or {}).get("p_fake")
            except asyncio.TimeoutError:
                pass

        # 收尾：把剩下的回包读一会儿
        end = asyncio.get_running_loop().time() + 2.0
        while asyncio.get_running_loop().time() < end:
            try:
                obj = json.loads(await asyncio.wait_for(ws.recv(), timeout=0.5))
                a = obj.get("audio") or {}
                rk = a.get("recheck")
                if rk and rk.get("p_fake") != last_p:
                    last_p = rk.get("p_fake")
                    print(f"  收尾 音频复核 p={last_p} verdict={rk.get('verdict')} "
                          f"windows={rk.get('windows')}")
                seen["audio_p"] = (a.get("recheck") or {}).get("p_fake")
                seen["fused"] = obj.get("fused") or seen.get("fused")
            except asyncio.TimeoutError:
                continue

    print(f"\n发出的音频块: {seq}  回包: {replies}")
    print(f"服务端当前音频分: {seen.get('audio_p')}")
    print(f"融合: {json.dumps(seen.get('fused'), ensure_ascii=False)}")

    verdict = None
    fused = seen.get("fused") or {}
    if fused.get("basis") and "audio" in (fused.get("basis") or []):
        verdict = "audio-used"
    ok = seen.get("audio_p") is not None and verdict == "audio-used"
    print("\n[%s] 音频分是否进入融合（basis 含 audio）" % ("PASS" if ok else "FAIL"))
    if expect in ("ai", "human"):
        p = seen.get("audio_p")
        got = "ai" if (p is not None and p >= 0.5) else "human"
        hit = p is not None and got == expect
        print("[%s] 期望 %s，实际 %s（p=%s）" % ("PASS" if hit else "FAIL", expect, got, p))
        ok = ok and hit
    return 0 if ok else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="ws://127.0.0.1:8000/ws/session")
    ap.add_argument("--token", default="dev-token")
    ap.add_argument("--wav", default="out/speech_fake_16k.wav")
    ap.add_argument("--seconds", type=float, default=14.0)
    ap.add_argument("--every", type=float, default=0.25, help="每块间隔（250ms 块用 0.25）")
    ap.add_argument("--expect", default="", choices=["", "ai", "human"])
    args = ap.parse_args()

    url = args.url if "token=" in args.url else f"{args.url}?token={args.token}"
    pcm = read_wav(ROOT / args.wav)
    print(f"素材 {args.wav}：{len(pcm) / 2 / 16000:.2f}s，循环播放")
    return asyncio.run(run(url, pcm, args.seconds, args.every, args.expect))


if __name__ == "__main__":
    raise SystemExit(main())
