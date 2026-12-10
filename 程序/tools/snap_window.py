"""抓目标窗口的一帧存 PNG，用来看清"现在会议画面到底是什么样"。

排查 ROI 问题时最需要的就是这张图：候选框为空，八成是画面真的没在动，
或者压根不是宫格。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from shared.imgio import imwrite
from tools.probe_windows import enum_windows

OUT_DIR = Path(__file__).resolve().parent.parent / "out"


def find_hwnd(title: str) -> int | None:
    ws = [w for w in enum_windows() if title.lower() in (w.title or "").lower()]
    if not ws:
        return None
    ws.sort(key=lambda w: w.width * w.height, reverse=True)
    return ws[0].hwnd


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--title", default="快速会议")
    ap.add_argument("--hwnd", type=int, default=0)
    ap.add_argument("--save", default="out/snapshot.png")
    ap.add_argument("--diff", type=int, default=6, help="打印连续帧的平均绝对差")
    args = ap.parse_args()

    hwnd = args.hwnd or find_hwnd(args.title)
    if not hwnd:
        print(f"[FAIL] 找不到标题含 {args.title!r} 的窗口")
        return 1

    from windows_capture import WindowsCapture

    frames: list[np.ndarray] = []
    cap = WindowsCapture(window_hwnd=int(hwnd), cursor_capture=False,
                         draw_border=False, minimum_update_interval=250)

    @cap.event
    def on_frame_arrived(frame, capture_control):  # noqa: ANN001
        buf = frame.frame_buffer
        if buf is None or buf.size == 0:
            return
        frames.append(np.ascontiguousarray(buf[:, :, :3]))
        if len(frames) >= 3:
            capture_control.stop()

    @cap.event
    def on_closed():  # noqa: ANN202
        pass

    cap.start()
    if not frames:
        print("[FAIL] 没抓到帧")
        return 1

    last = frames[-1]
    h, w = last.shape[:2]
    out = Path(args.save)
    if not out.is_absolute():
        out = OUT_DIR / out.name
    imwrite(out, last)
    print(f"帧数 {len(frames)}  尺寸 {w}x{h}  已存 {out}")

    import cv2

    for i in range(1, len(frames)):
        d = cv2.absdiff(frames[i], frames[i - 1])
        gray = cv2.cvtColor(d, cv2.COLOR_BGR2GRAY)
        over = int((gray > args.diff).sum())
        print(f"帧 {i - 1}->{i}：平均差 {gray.mean():.3f}  超阈值像素 {over} "
              f"({over / (w * h) * 100:.2f}%)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
