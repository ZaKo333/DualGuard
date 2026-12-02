# -*- coding: utf-8 -*-
"""首警延迟实测：把一段视频当"实时画面"喂进服务端 WS，量从第一帧到首次告警的时间。

为什么用文件回放而不是真开会：
  开会会引入"人按按钮 / 切窗口 / 网络抖动"的噪声，量出来的是人的反应时间，不是系统的。
  这里固定两件事——① 画面按生产口径裁人脸补丁（人脸框 + 22% 边距 → 短边上限 384 → JPEG）；
  ② 以 4 fps 等间隔发送，和服务端 `capture.fps=4` 一致。于是 t=0 是"第一帧可疑画面到达服务端"，
  首警时间就是系统自己的检测延迟。

用法：
    python tools/probe_alarm_latency.py --video "<假样本.mp4>"
    python tools/probe_alarm_latency.py --video "<真人.mp4>" --seconds 60      # 反向量：该 0 告警
    python tools/probe_alarm_latency.py --video a.mp4 --out csv

判读：
    first_alarm_s  —— 首次 `fused.state == "gated"`（弹窗）的时刻，**这才是首警延迟**；
    first_high_s   —— 首次 `fused.level == "high"`（进入告警带但还没攒够命中数）；
    fused p75      —— 告警前的分数水位，用来判断"离告警线多远"。
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import statistics
import sys
import time
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from shared.protocol import Frame, MsgType  # noqa: E402


def _yunet_path() -> Path | None:
    """YuNet 模型：复制到 ASCII 临时路径（中文路径会让 FaceDetectorYN_create 静默降级成空检测）。"""
    import shutil
    import tempfile

    for cand in (
        Path(__file__).resolve().parent.parent / "models" / "yunet.onnx",
        Path(__file__).resolve().parent.parent.parent / "鉴真模型2" / "RealHuman-Detection-Suite-v2.1"
        / "RealHuman-Detection-Suite" / "rh-ai-detector" / "models" / "front"
        / "face_detection_yunet_2023mar.onnx",
    ):
        if cand.exists():
            dst = Path(tempfile.gettempdir()) / "lat_yunet.onnx"
            if not dst.exists() or dst.stat().st_size != cand.stat().st_size:
                shutil.copyfile(cand, dst)
            return dst
    return None


class Det:
    def __init__(self, w: int, h: int) -> None:
        p = _yunet_path()
        self.ok = p is not None
        self.det = cv2.FaceDetectorYN_create(str(p), "", (w, h), 0.6, 0.3, 5000) if self.ok else None

    def box(self, bgr: np.ndarray):
        if not self.ok:
            return None
        h, w = bgr.shape[:2]
        self.det.setInputSize((w, h))
        _n, faces = self.det.detect(bgr)
        if faces is None or len(faces) == 0:
            return None
        f = max(faces, key=lambda r: r[2] * r[3])
        return int(f[0]), int(f[1]), int(f[2]), int(f[3])


def payload_for(bgr: np.ndarray, det: Det, max_side: int, quality: int):
    """按生产口径裁人脸补丁并编码；返回 (jpg_bytes, face_px, patch_px)。"""
    box = det.box(bgr)
    if box is None:
        return None, 0, 0
    fx, fy, fw, fh = box
    pad = int(max(fw, fh) * 0.22)
    h, w = bgr.shape[:2]
    x0, y0 = max(0, fx - pad), max(0, fy - pad)
    x1, y1 = min(w, fx + fw + pad), min(h, fy + fh + pad)
    if x1 - x0 < 64 or y1 - y0 < 64:
        crop = bgr
    else:
        crop = np.ascontiguousarray(bgr[y0:y1, x0:x1])
    ch, cw = crop.shape[:2]
    long_side = max(cw, ch)
    if long_side > max_side:
        s = max_side / long_side
        crop = cv2.resize(crop, (max(1, int(cw * s)), max(1, int(ch * s))), interpolation=cv2.INTER_AREA)
    ok, enc = cv2.imencode(".jpg", crop, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
    if not ok:
        return None, min(fw, fh), 0
    return enc.tobytes(), int(min(fw, fh)), int(min(crop.shape[:2]))


async def run(args) -> int:
    import websockets

    cap = cv2.VideoCapture(str(Path(args.video)))
    if not cap.isOpened():
        print(f"[ERR] 打不开视频：{args.video}")
        return 2
    fps_src = cap.get(cv2.CAP_PROP_FPS) or 25.0
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    ok, first = cap.read()
    if not ok:
        print("[ERR] 视频读不出帧")
        return 2
    h, w = first.shape[:2]
    det = Det(w, h)
    if not det.ok:
        print("[WARN] 找不到 YuNet，退化成整帧发送（分数会比生产口径低）")

    step = max(1, int(round(fps_src / args.fps)))
    url = f"{args.url}?token={args.token}"
    rows: list[dict] = []
    t0 = None
    first_alarm = None
    first_high = None
    sent = 0
    seq = 0

    print(f"源 {Path(args.video).name}  {w}x{h} @{fps_src:.2f}fps  抽帧步长 {step}（送 {args.fps}fps）")
    async with websockets.connect(url, max_size=None) as ws:
        hello = json.loads(await ws.recv())
        print(f"hello: face_backend={hello.get('face_backend')} demo={hello.get('demo')}")

        async def reader():
            nonlocal first_alarm, first_high
            while True:
                try:
                    raw = await ws.recv()
                except Exception:
                    return
                if isinstance(raw, bytes):
                    continue
                try:
                    msg = json.loads(raw)
                except Exception:
                    continue
                if msg.get("type") != "frame" and "fused" not in msg:
                    continue
                fused = msg.get("fused") or {}
                face = msg.get("face") or {}
                t = time.perf_counter() - (t0 or time.perf_counter())
                row = {
                    "t_s": round(t, 2),
                    "seq": msg.get("seq"),
                    "p_fake": face.get("p_fake"),
                    "grade": (face.get("quality") or {}).get("grade"),
                    "face_px": (face.get("quality") or {}).get("face_px"),
                    "state": fused.get("state"),
                    "level": fused.get("level"),
                    "ema": fused.get("ema"),
                    "hits": fused.get("hits"),
                    "need_hits": fused.get("need_hits"),
                    "live": fused.get("live"),
                    "recheck_p": (msg.get("recheck") or {}).get("p_fake"),
                }
                rows.append(row)
                if row["level"] == "high" and first_high is None:
                    first_high = t
                if row["state"] == "gated" and first_alarm is None:
                    first_alarm = t
                    print(f"  ★ 首警 t={t:.2f}s  p_fake={row['p_fake']} ema={row['ema']} hits={row['hits']}")

        rtask = asyncio.create_task(reader())
        send_task_start = time.perf_counter()
        t0 = send_task_start
        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
        idx = 0
        limit = args.frames or 10 ** 9
        while sent < limit:
            ok, bgr = cap.read()
            if not ok:
                if not args.loop:
                    break
                cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                continue
            if idx % step:
                idx += 1
                continue
            idx += 1
            jpg, face_px, patch_px = payload_for(bgr, det, args.max_side, args.quality)
            if jpg is None:
                continue
            seq += 1
            meta = {"frame_idx": sent, "face_px": face_px, "patch_px": patch_px,
                    "fps": args.fps, "w": w, "h": h}
            frame = Frame(mtype=MsgType.FACE_ROI_JPEG, seq=seq,
                          t_ms=int((time.perf_counter() - send_task_start) * 1000),
                          meta=meta, payload=jpg)
            await ws.send(frame.to_bytes())
            sent += 1
            target = send_task_start + sent / args.fps
            delay = target - time.perf_counter()
            if delay > 0:
                await asyncio.sleep(delay)
            if args.seconds and (time.perf_counter() - send_task_start) >= args.seconds:
                break
        # 尾窗：等最后几批回包（复核是批量异步的，要留时间）
        tail_until = time.perf_counter() + args.tail
        while time.perf_counter() < tail_until:
            await asyncio.sleep(0.05)
        rtask.cancel()

    pf = [r["p_fake"] for r in rows if isinstance(r["p_fake"], (int, float))]
    grade_hist: dict[int, int] = {}
    for r in rows:
        if isinstance(r["grade"], int):
            grade_hist[r["grade"]] = grade_hist.get(r["grade"], 0) + 1
    print(f"\n收到 {len(rows)} 条回包 / 发了 {sent} 帧")
    if pf:
        pf_sorted = sorted(pf)
        def q(p):
            k = min(len(pf_sorted) - 1, int(round(p * (len(pf_sorted) - 1))))
            return pf_sorted[k]
        print(f"p_fake  p50={q(.5):.3f} p75={q(.75):.3f} p95={q(.95):.3f} max={max(pf):.3f}")
    print(f"首次 level=high : {first_high if first_high is not None else '—'} s")
    print(f"首次 gated(弹窗): {first_alarm if first_alarm is not None else '未告警'} s")
    print(f"退化档 hist     : {grade_hist}")
    if args.out:
        p = Path(args.out)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("w", encoding="utf-8-sig", newline="") as f:
            wtr = csv.DictWriter(f, fieldnames=list(rows[0].keys()) if rows else ["t_s"])
            wtr.writeheader()
            wtr.writerows(rows)
        print(f"逐条已写 {p}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--url", default="ws://127.0.0.1:8000/ws/session")
    ap.add_argument("--token", default="dev-token")
    ap.add_argument("--fps", type=float, default=4.0)
    ap.add_argument("--max-side", type=int, default=384, help="人脸补丁短边上限（生产 384）")
    ap.add_argument("--quality", type=int, default=80, help="JPEG 质量（生产 75~80）")
    ap.add_argument("--frames", type=int, default=0)
    ap.add_argument("--seconds", type=float, default=0.0)
    ap.add_argument("--tail", type=float, default=20.0, help="发完后再等多久收尾包")
    ap.add_argument("--loop", action="store_true", help="视频放完从头再来")
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
