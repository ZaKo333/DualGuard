# -*- coding: utf-8 -*-
"""标定"拍屏 vs 直拍"的四个频域量：给出实测数值，用来定 recapture 阈值。

两种输入：
- 会议窗口（现在摄像头对着屏幕）：`--hwnd 396054`
- 直接读视频：`--video 鉴真基线测试\\视频\\L0\\xxx.mp4`

输出每帧四量与中位数，方便对照 `server/core/recapture.py` 的门槛。
"""
from __future__ import annotations

import argparse
import statistics
import sys
import threading
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from client.facedet import FaceDet  # noqa: E402
from server.core import recapture  # noqa: E402


def frames_from_hwnd(hwnd: int, n: int, fps: float):
    from windows_capture import WindowsCapture

    got: list = []
    stop = threading.Event()
    cap = WindowsCapture(cursor_capture=False, draw_border=False, window_hwnd=hwnd,
                         minimum_update_interval=max(int(1000 / max(fps, 1.0)), 16))

    @cap.event
    def on_frame_arrived(frame, capture_control):  # noqa: ANN001
        buf = frame.frame_buffer
        got.append(np.ascontiguousarray(buf[:, :, :3]).copy() if buf.ndim == 3 else buf.copy())
        if len(got) >= n:
            stop.set()
            capture_control.stop()

    @cap.event
    def on_closed():
        stop.set()

    th = threading.Thread(target=cap.start, daemon=True)
    th.start()
    stop.wait(timeout=n / max(fps, 1.0) + 9.0)
    return got


def frames_from_video(path: Path, n: int, fps: float):
    cap = cv2.VideoCapture(str(path))
    src_fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    step = max(1, int(round(src_fps / max(fps, 1.0))))
    out, idx = [], 0
    while len(out) < n:
        ok, fr = cap.read()
        if not ok:
            break
        if idx % step == 0:
            out.append(fr)
        idx += 1
    cap.release()
    return out


def patches(frames, det: FaceDet, pad: float = 0.22) -> list:
    out = []
    for fr in frames:
        got = det.detect(fr)
        if not got:
            continue
        x, y, w, h = max(got, key=lambda b: b[2] * b[3])[:4]
        p = int(max(w, h) * pad)
        H, W = fr.shape[:2]
        x0, y0 = max(0, x - p), max(0, y - p)
        x1, y1 = min(W, x + w + p), min(H, y + h + p)
        out.append(fr[y0:y1, x0:x1])
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hwnd", type=int, default=0)
    ap.add_argument("--video")
    ap.add_argument("--frames", type=int, default=12)
    ap.add_argument("--fps", type=float, default=6.0)
    args = ap.parse_args()

    if args.video:
        frames = frames_from_video(Path(args.video), args.frames, args.fps)
        tag = Path(args.video).name
    elif args.hwnd:
        frames = frames_from_hwnd(args.hwnd, args.frames, args.fps)
        tag = f"hwnd={args.hwnd}"
    else:
        print("给 --hwnd 或 --video")
        return 2

    det = FaceDet()
    ps = patches(frames, det)
    print(f"{tag}: 抓到 {len(frames)} 帧，检出人脸 {len(ps)} 帧")
    if not ps:
        return 1
    feat = recapture.features(ps)
    print("特征：", feat)
    print("判定：", recapture.classify(feat))

    # 逐帧明细，方便看漂移是否稳定
    prev = None
    for i, p in enumerate(ps):
        gray, bgr = recapture._prep(p)
        mag, med = recapture._spectrum(gray)
        pk = recapture._peaks(mag, med, recapture.RecaptureConfig().peak_k)
        pairs = recapture._pairs(pk, recapture.RecaptureConfig())
        cur = [(q[0], q[1]) for q in pk[:3]]
        d = 0.0
        if prev and cur:
            n = min(len(prev), len(cur))
            d = float(np.mean([np.hypot(cur[k][0] - prev[k][0], cur[k][1] - prev[k][1])
                               for k in range(n)]))
        prev = cur
        print(f"  帧{i:02d} pairs={pairs:2d} chroma={recapture._chroma_ratio(bgr):.3f} "
              f"lap={recapture._lap_ratio(gray):.2f} drift={d:.2f} 峰值={len(pk)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
