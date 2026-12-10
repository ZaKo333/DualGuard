"""端到端联调：窗口画面 + 系统回环音频 → WebSocket → 服务端分数。

这是 M1+M2 的验收脚本，也是将来客户端 main 循环的最小原型：
    抓窗口(WGC) ──┐
                   ├─ 编码 ── WS 上行 ── 服务端 ── 下行 JSON ── 打印/弹窗
    抓回环(声音) ──┘

用法（先起服务端）：
    python -m uvicorn server.api.main:app --host 127.0.0.1 --port 8000
    python tools/probe_stream.py --title "SY-TEST" --seconds 15 --tone
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import threading
import time
from collections import deque
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from shared.imgio import encode_jpeg  # noqa: E402
from shared.protocol import AUDIO_CHUNK_SAMPLES, AUDIO_SR, Frame, MsgType  # noqa: E402


class Counters:
    def __init__(self) -> None:
        self.face_sent = 0
        self.face_bytes = 0
        self.audio_sent = 0
        self.audio_bytes = 0
        self.replies = 0
        self.alerts = 0
        self.rtt = deque(maxlen=500)
        self.sent_at: dict[int, float] = {}
        self.errors: list[str] = []
        self.face_note: str = ""
        self.audio_note: str = ""
        self.face_scored = 0      # 拿到 p_fake 的次数
        self.last_face_p: float | None = None
        self.last_fused: str | None = None

    def summary(self) -> dict:
        r = sorted(self.rtt)
        return {
            "face_sent": self.face_sent,
            "face_kb": round(self.face_bytes / 1024, 1),
            "audio_sent": self.audio_sent,
            "audio_kb": round(self.audio_bytes / 1024, 1),
            "replies": self.replies,
            "face_scored": self.face_scored,
            "last_face_p": self.last_face_p,
            "alerts": self.alerts,
            "rtt_p50": round(r[len(r) // 2], 1) if r else None,
            "rtt_p95": round(r[int(len(r) * 0.95)], 1) if r else None,
            "errors": self.errors[-3:],
        }


async def run(args: argparse.Namespace) -> int:
    import websockets

    c = Counters()
    face_q: asyncio.Queue = asyncio.Queue(maxsize=8)
    audio_q: asyncio.Queue = asyncio.Queue(maxsize=32)
    stop = threading.Event()
    loop = asyncio.get_running_loop()

    # ---------------- 视频生产（WGC 自己的线程）
    if not args.no_video:
        from windows_capture import WindowsCapture

        kw = {"cursor_capture": False, "draw_border": False,
              "minimum_update_interval": max(1, int(1000 / args.fps))}
        if args.hwnd:
            kw["window_hwnd"] = int(args.hwnd)
        else:
            kw["window_name"] = args.title
        cap = WindowsCapture(**kw)
        frame_err: list[str] = []

        @cap.event
        def on_frame_arrived(frame, capture_control):
            if stop.is_set():
                capture_control.stop()
                return
            try:
                bgr = frame.frame_buffer[:, :, :3]
                if args.roi:
                    x, y, w, h = (int(v) for v in args.roi.split(","))
                    bgr = bgr[y : y + h, x : x + w]
                if bgr.shape[1] > args.max_width:
                    import cv2

                    scale = args.max_width / bgr.shape[1]
                    bgr = cv2.resize(bgr, (args.max_width, int(bgr.shape[0] * scale)),
                                     interpolation=cv2.INTER_AREA)
                jpg = encode_jpeg(np.ascontiguousarray(bgr), args.quality)

                def push():
                    if face_q.full():  # 实时优先：塞不下就丢最旧的
                        try:
                            face_q.get_nowait()
                        except asyncio.QueueEmpty:
                            pass
                    face_q.put_nowait(jpg)

                loop.call_soon_threadsafe(push)
            except Exception as e:  # noqa: BLE001
                frame_err.append(f"{type(e).__name__}: {e}")

        @cap.event
        def on_closed():
            pass

        def capture_thread():
            try:
                cap.start()
            except Exception as e:  # noqa: BLE001
                frame_err.append(f"capture: {type(e).__name__}: {e}")

        threading.Thread(target=capture_thread, daemon=True).start()
    else:
        frame_err = []

    # ---------------- 音频生产（soundcard 线程）
    audio_err: list[str] = []
    if not args.no_audio:
        def audio_thread():
            try:
                import soundcard as sc

                from shared.audio_devices import pick_loopback

                pick = pick_loopback(args.device)
                if pick.device is None:
                    audio_err.append(pick.note or "没有 loopback 设备")
                    return
                dev = pick.device
                print(f"音频设备：{dev.name}（{pick.note}）")
                if args.tone:
                    spk = sc.default_speaker()
                    sr = 48000
                    t = np.arange(int(sr * 0.5)) / sr
                    tone = (0.25 * np.sin(2 * np.pi * 1000 * t)).astype(np.float32)
                    stereo = np.stack([tone, tone], axis=1)

                    def play_loop():
                        while not stop.is_set():
                            try:
                                spk.play(stereo, samplerate=sr)
                            except Exception:  # noqa: BLE001  退出时设备已关，忽略
                                return
                            time.sleep(0.05)

                    threading.Thread(target=play_loop, daemon=True).start()

                with dev.recorder(samplerate=AUDIO_SR, channels=2) as rec:
                    while not stop.is_set():
                        buf = rec.record(numframes=AUDIO_CHUNK_SAMPLES)
                        if buf is None or len(buf) == 0:
                            continue
                        mono = buf.mean(axis=1) if buf.ndim > 1 else buf
                        pcm = (np.clip(mono, -1, 1) * 32767).astype("<i2").tobytes()

                        def push(pcm=pcm):
                            if audio_q.full():
                                try:
                                    audio_q.get_nowait()
                                except asyncio.QueueEmpty:
                                    pass
                            audio_q.put_nowait(pcm)

                        loop.call_soon_threadsafe(push)
            except Exception as e:  # noqa: BLE001
                audio_err.append(f"{type(e).__name__}: {e}")

        threading.Thread(target=audio_thread, daemon=True).start()

    # ---------------- 连接
    url = f"{args.url}?token={args.token}"
    print(f"连接 {args.url.split('?')[0]}")
    async with websockets.connect(url, max_size=8 * 1024 * 1024) as ws:
        hello = json.loads(await ws.recv())
        print(f"服务端就绪：sid={hello.get('sid')} 协议={hello.get('protocol')} "
              f"人脸后端={hello.get('face_backend')} 可用={hello.get('face_available')} "
              f"demo={hello.get('demo')}")

        await ws.send(json.dumps({
            "type": "config", "fps": args.fps, "audio_sr": AUDIO_SR,
            "audio_chunk_ms": 250, "roi": args.roi or None, "max_width": args.max_width,
        }))

        seq = 0
        t0 = time.perf_counter()
        deadline = t0 + args.seconds

        async def face_sender():
            nonlocal seq
            while time.perf_counter() < deadline:
                try:
                    jpg = await asyncio.wait_for(face_q.get(), timeout=0.5)
                except asyncio.TimeoutError:
                    continue
                seq += 1
                frm = Frame(MsgType.FACE_ROI_JPEG, seq, int((time.perf_counter() - t0) * 1000),
                            {"w": 0, "h": 0}, jpg)
                c.sent_at[seq] = time.perf_counter()
                c.face_sent += 1
                c.face_bytes += len(jpg)
                await ws.send(frm.to_bytes())

        async def audio_sender():
            nonlocal seq
            while time.perf_counter() < deadline:
                try:
                    pcm = await asyncio.wait_for(audio_q.get(), timeout=0.5)
                except asyncio.TimeoutError:
                    continue
                seq += 1
                frm = Frame(MsgType.AUDIO_PCM16, seq, int((time.perf_counter() - t0) * 1000),
                            {"sr": AUDIO_SR}, pcm)
                c.sent_at[seq] = time.perf_counter()
                c.audio_sent += 1
                c.audio_bytes += len(pcm)
                await ws.send(frm.to_bytes())

        async def receiver():
            nonlocal stop
            while time.perf_counter() < deadline:
                try:
                    txt = await asyncio.wait_for(ws.recv(), timeout=0.5)
                except asyncio.TimeoutError:
                    continue
                except Exception:  # noqa: BLE001
                    break
                c.replies += 1
                obj = json.loads(txt)
                s = obj.get("seq", -1)
                if s in c.sent_at:
                    c.rtt.append((time.perf_counter() - c.sent_at.pop(s)) * 1000)
                if "error" in obj:
                    c.errors.append(obj["error"])
                face = obj.get("face") or {}
                au = obj.get("audio") or {}
                fu = obj.get("fused") or {}
                if face.get("note"):
                    c.face_note = face["note"]
                if face.get("p_fake") is not None:
                    c.face_scored += 1
                    c.last_face_p = face["p_fake"]
                if au.get("note"):
                    c.audio_note = au["note"]
                if fu.get("level"):
                    c.last_fused = fu["level"]
                if fu.get("state") == "gated":
                    c.alerts += 1
                if c.replies % max(1, args.print_every) == 0:
                    rtt = f"{c.rtt[-1]:.0f}ms" if c.rtt else "-"
                    print(f"  #{c.replies} face_p={c.last_face_p} scored={c.face_scored} "
                          f"level={au.get('level_dbfs')}dBFS fused={c.last_fused} rtt={rtt}")

        await asyncio.gather(face_sender(), audio_sender(), receiver())
        stop.set()
        await ws.send(json.dumps({"type": "bye"}))

    await asyncio.sleep(0.3)
    print()
    print("=== 本次会话 ===")
    for k, v in c.summary().items():
        print(f"  {k}: {v}")
    print(f"  人脸通道说明: {c.face_note or '-'}")
    print(f"  音频通道说明: {c.audio_note or '-'}")
    for e in (frame_err + audio_err)[:3]:
        print(f"  [采集异常] {e}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="ws://127.0.0.1:8000/ws/session")
    ap.add_argument("--token", default="dev-token")
    ap.add_argument("--title", default="")
    ap.add_argument("--hwnd", type=int, default=0)
    ap.add_argument("--roi", default="")
    ap.add_argument("--fps", type=float, default=4.0)
    ap.add_argument("--max-width", type=int, default=640)
    ap.add_argument("--quality", type=int, default=80)
    ap.add_argument("--seconds", type=float, default=15.0)
    ap.add_argument("--device", default="")
    ap.add_argument("--tone", action="store_true", help="播放 1kHz 音，验证音频链路")
    ap.add_argument("--no-video", action="store_true")
    ap.add_argument("--no-audio", action="store_true")
    ap.add_argument("--print-every", type=int, default=8)
    args = ap.parse_args()
    if not args.no_video and not args.hwnd and not args.title:
        print("需要 --hwnd 或 --title（或 --no-video）")
        return 2
    return asyncio.run(run(args))


if __name__ == "__main__":
    sys.exit(main())
