# -*- coding: utf-8 -*-
"""量"翻拍静态照片" vs "真人" 的运动特征，为补一条静止判据做标定。

两条输入：
- 会议窗口（现在播的是照片）：`--hwnd`
- 真人录像（L0 的 mp4）：`--video`

对每帧取三个量：
1. `pix`  64x64 灰度帧间差均值（现在线上用的就是这个，阈值 0.35/0.8）
2. `box`  人脸框中心位移（px）——照片恒为 0，真人哪怕不动也有 0.5~3px 呼吸位移
3. `scale` 人脸框短边相对变化（%）——照片 0，真人呼吸会带 0.2~1%

结论用来定"几何静止"的阈值：它和 `pix` 是两把不同的尺子，
翻拍屏幕时 `pix` 被摩尔纹/刷新闪动撑高，但 `box`/`scale` 仍是 0。
"""
from __future__ import annotations

import argparse
import statistics
import sys
import threading
import time
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from client.facedet import FaceDet  # noqa: E402


def frames_from_meeting(hwnd: int, n: int, fps: float):
    from windows_capture import WindowsCapture

    got: list = []
    done = threading.Event()
    cap = WindowsCapture(cursor_capture=False, draw_border=False, window_hwnd=hwnd,
                         minimum_update_interval=max(int(1000 / max(fps, 1.0)), 16))

    @cap.event
    def on_frame_arrived(frame, capture_control):  # noqa: ANN001
        buf = frame.frame_buffer
        got.append(np.ascontiguousarray(buf[:, :, :3]) if buf.ndim == 3 else buf)
        if len(got) >= n:
            done.set()
            capture_control.stop()

    @cap.event
    def on_closed():
        done.set()

    cap.start()
    done.wait(timeout=max(6.0, n / max(fps, 1.0) + 4.0))
    try:
        cap.stop()
    except Exception:  # noqa: BLE001
        pass
    return got[:n]


def frames_from_video(path: Path, n: int, fps: float):
    cap = cv2.VideoCapture(str(path))
    src_fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    step = max(1, int(round(src_fps / fps)))
    got = []
    i = 0
    while len(got) < n:
        ok, bgr = cap.read()
        if not ok:
            break
        if i % step == 0:
            got.append(bgr)
        i += 1
    cap.release()
    return got


def measure(frames, det: FaceDet):
    if len(frames) < 3:
        return {}
    pix, box, scale = [], [], []
    prev_small = None
    prev = None
    misses = 0
    for bgr in frames:
        small = cv2.resize(cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY), (64, 64), interpolation=cv2.INTER_AREA)
        if prev_small is not None:
            pix.append(float(np.mean(cv2.absdiff(small, prev_small))))
        prev_small = small
        faces = det.detect(bgr)
        if not faces:
            misses += 1
            continue
        x, y, fw, fh, _s = max(faces, key=lambda r: r[2] * r[3])
        cur = (x + fw / 2.0, y + fh / 2.0, min(fw, fh))
        if prev:
            box.append(float(np.hypot(cur[0] - prev[0], cur[1] - prev[1])))
            scale.append(abs(cur[2] - prev[2]) / max(prev[2], 1.0) * 100.0)
        prev = cur

    def stat(v):
        if not v:
            return "n/a"
        s = sorted(v)
        return (f"p50={statistics.median(s):5.3f} p90={s[min(len(s) - 1, int(len(s) * 0.9))]:5.3f} "
                f"max={s[-1]:5.3f}")

    return {"frames": len(frames), "misses": misses,
            "pix": stat(pix), "box": stat(box), "scale": stat(scale),
            "_box": box}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hwnd", type=int, default=0)
    ap.add_argument("--video", type=Path, action="append", default=[])
    ap.add_argument("--frames", type=int, default=50)
    ap.add_argument("--fps", type=float, default=8.0)
    args = ap.parse_args()

    det = FaceDet()

    def show(title: str, m: dict) -> None:
        print(f"\n[{title}]  帧 {m.get('frames')}  无脸帧 {m.get('misses')}")
        print(f"  pix   {m.get('pix')}   (64x64 灰度帧间差，线上静止阈值 0.35)")
        print(f"  box   {m.get('box')}   (人脸框中心位移 px)")
        print(f"  scale {m.get('scale')}   (短边相对变化 %)")
        b = m.get("_box") or []
        if b:
            print(f"  <0.5px 的帧占比 {sum(1 for v in b if v < 0.5) / len(b):.0%}"
                  f"   <0.2% 缩放变化占比 "
                  f"{sum(1 for v in (m.get('_scale') or []) if v < 0.2) / max(len(m.get('_scale') or [1]), 1):.0%}")

    if args.hwnd:
        show(f"会议窗口 hwnd={args.hwnd}（翻拍照片）",
             measure(frames_from_meeting(args.hwnd, args.frames, args.fps), det))
    for path in args.video:
        show(f"真人 {path.name}", measure(frames_from_video(path, args.frames, args.fps), det))
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
