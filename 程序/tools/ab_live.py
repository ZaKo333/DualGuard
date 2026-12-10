"""同一批真实会议数据，对比两套上游模型（v2.0 / v2.1）。

为什么不在线同时打两边：两套权重各占 1.2GB+，同时加载会互相挤 CPU，
且两次直播看到的是不同画面——那不是"同一批数据的不同判断"。
这里把**一次采集**落盘（人脸补丁 JPEG + 一段回环音频），再分别对两套
后端打分，保证输入逐字节相同。

用法：
    python tools\\ab_live.py capture --hwnd 3410900 --seconds 20
    python tools\\ab_live.py score  --url http://127.0.0.1:20091 --audio-url http://127.0.0.1:20092 --tag v21
    python tools\\ab_live.py score  --url http://127.0.0.1:20091 --audio-url http://127.0.0.1:20092 --tag v20
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from shared.audio_devices import pick_loopback  # noqa: E402
from shared.imgio import imwrite  # noqa: E402

OUT = ROOT / "out" / "ab_live"
KEY = os.environ.get("SHENYING_RECHECK_KEY", "")


def capture(hwnd: int, seconds: float, fps: float, audio_seconds: float) -> int:
    """抓人脸补丁 + 回环音频。补丁口径与服务端一致：脸 +22% 边距、短边 <160 放大。"""
    from windows_capture import WindowsCapture
    from client.facedet import FaceDet

    OUT.mkdir(parents=True, exist_ok=True)
    for old in OUT.glob("*.jpg"):
        old.unlink()

    det = FaceDet()
    saved = 0
    interval = 1.0 / max(fps, 0.5)
    t_end = time.time() + seconds
    last = 0.0
    stop = False
    err: list[str] = []

    cap = WindowsCapture(
        window_hwnd=hwnd,
        cursor_capture=False,
        draw_border=False,
        minimum_update_interval=int(1000 / max(fps, 0.5)),
    )

    @cap.event
    def on_frame_arrived(frame, capture_control):
        nonlocal saved, last
        now = time.time()
        if now - last < interval:
            return
        last = now
        bgr = np.ascontiguousarray(frame.frame_buffer[:, :, :3])
        faces = det.detect(bgr)
        if not faces:
            err.append("no_face")
            return
        x, y, w, h, _sc = max(faces, key=lambda f: f[4] * f[2] * f[3])
        m = int(round(max(w, h) * 0.22))
        x0, y0 = max(0, x - m), max(0, y - m)
        x1, y1 = min(bgr.shape[1], x + w + m), min(bgr.shape[0], y + h + m)
        patch = bgr[y0:y1, x0:x1].copy()
        if min(patch.shape[:2]) < 160:
            s = 160.0 / min(patch.shape[:2])
            patch = cv2.resize(patch, None, fx=s, fy=s, interpolation=cv2.INTER_CUBIC)
        imwrite(OUT / f"f{saved:02d}_{min(w, h)}px.jpg", patch)
        saved += 1
        if now >= t_end:
            capture_control.stop()

    @cap.event
    def on_closed():
        pass

    cap.start()

    # 音频单独录：会议音频走出机房回环，与人脸抓取互不干扰
    wav_path = OUT / "audio.wav"
    dev = pick_loopback()
    import soundcard as sc

    sr = 16000
    mic = sc.get_microphone(str(dev.device.name), include_loopback=True)
    with mic.recorder(samplerate=sr, channels=1) as rec:
        rec.record(numframes=int(sr * 0.2))          # 丢开头几帧，等流稳定
        data = rec.record(numframes=int(sr * audio_seconds))
    pcm = (np.clip(data.ravel(), -1, 1) * 32767).astype(np.int16)
    import wave

    with wave.open(str(wav_path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())
    peak = float(np.max(np.abs(data))) if data.size else 0.0

    meta = {
        "hwnd": hwnd,
        "frames": saved,
        "no_face": len(err),
        "audio_s": audio_seconds,
        "audio_peak": round(peak, 4),
        "device": dev.device.name,
        "captured_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    (OUT / "capture.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[capture] 帧 {saved} 张（无脸跳过 {len(err)}）、音频 {audio_seconds}s peak={peak:.4f} 设备={dev.device.name}")
    if peak < 0.002:
        print("[warn] 回环几乎没声音：对面可能没说话，音频对照结果会没意义")
    return 0


def score(url: str, audio_url: str, tag: str) -> int:
    from server.core.recheck import RemoteRecheck
    from server.core.audio_recheck import RemoteAudioRecheck

    jpgs = sorted(OUT.glob("*.jpg"))
    if not jpgs:
        print(f"[FAIL] {OUT} 里没有帧，先跑 capture")
        return 2
    re = RemoteRecheck(url, key=KEY, endpoint="/api/v1/detect/cascade", timeout_s=60.0)
    rows = []
    for p in jpgs:
        out = re.analyze([p.read_bytes()], {"source": "ab"})
        rows.append({"frame": p.stem, "p_fake": None if out is None else out.p_fake,
                     "verdict": "" if out is None else out.verdict,
                     "ms": None if out is None else round(out.latency_ms, 1),
                     "note": "" if out is None else out.note})

    audio = None
    wav = OUT / "audio.wav"
    if audio_url and wav.exists():
        ar = RemoteAudioRecheck(audio_url, key=KEY, endpoint="/api/v1/detect/voice", timeout_s=120.0)
        import wave

        with wave.open(str(wav), "rb") as w:
            pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
        aout = ar.analyze(pcm, 16000)
        audio = None if aout is None else {"p_fake": aout.p_fake, "verdict": aout.verdict,
                                           "ms": round(aout.latency_ms, 1), "note": aout.note}

    vals = [r["p_fake"] for r in rows if r["p_fake"] is not None]
    summary = {
        "tag": tag, "url": url, "audio_url": audio_url,
        "n": len(rows), "scored": len(vals),
        "median": round(float(np.median(vals)), 4) if vals else None,
        "max": round(max(vals), 4) if vals else None,
        "min": round(min(vals), 4) if vals else None,
        "ms_median": round(float(np.median([r["ms"] for r in rows if r["ms"]])), 1) if vals else None,
        "audio": audio, "frames": rows,
    }
    (OUT / f"score_{tag}.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"\n== {tag}  ({url}) ==")
    print(f"{'帧':<14}{'p_fake':>8}{'结论':>10}{'耗时ms':>9}  备注")
    for r in rows:
        p = "-" if r["p_fake"] is None else f"{r['p_fake']:.4f}"
        print(f"{r['frame']:<14}{p:>8}{r['verdict']:>10}{str(r['ms'] or '-'):>9}  {r['note'][:40]}")
    if audio:
        p = "-" if audio["p_fake"] is None else f"{audio['p_fake']:.4f}"
        print(f"{'[audio]':<14}{p:>8}{audio['verdict']:>10}{str(audio['ms']):>9}  {audio['note'][:40]}")
    print(f"中位 {summary['median']} / 最大 {summary['max']} / 最小 {summary['min']} / 单帧中位 {summary['ms_median']}ms")
    return 0


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="同一批真实会议数据的模型对照")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("capture")
    c.add_argument("--hwnd", type=int, required=True)
    c.add_argument("--seconds", type=float, default=20.0)
    c.add_argument("--fps", type=float, default=2.0)
    c.add_argument("--audio-seconds", type=float, default=6.0)
    s = sub.add_parser("score")
    s.add_argument("--url", required=True)
    s.add_argument("--audio-url", default="")
    s.add_argument("--tag", required=True)
    args = ap.parse_args(argv[1:])
    if args.cmd == "capture":
        return capture(args.hwnd, args.seconds, args.fps, args.audio_seconds)
    return score(args.url, args.audio_url, args.tag)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
