"""逐步打印 ROI 候选与打分，用来判断"择优"是真的选对人还是瞎猜中了。

用法：
    python tools/probe_roi_diag.py --hwnd 985636 --frames 12

和 probe_roi.py 的区别：它只报最终结果，这个工具逐帧打印每个候选的
rect / 运动能量 / 人脸占比 / 总分，并落一张标注了**全部**候选的图。
宫格里到底该选哪一格，靠数字看不出来，必须看图。
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from client.roi import MeetingRoiFinder, _iou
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
    ap.add_argument("--frames", type=int, default=12)
    ap.add_argument("--fps", type=float, default=4.0)
    ap.add_argument("--save", default="out/roi_diag.png")
    args = ap.parse_args()

    hwnd = args.hwnd or find_hwnd(args.title)
    if not hwnd:
        print(f"[FAIL] 找不到标题含 {args.title!r} 的窗口")
        return 1

    from windows_capture import WindowsCapture

    finder = MeetingRoiFinder()
    frames: list[np.ndarray] = []
    ms: list[float] = []
    boxes: list[object] = []
    cap = WindowsCapture(
        window_hwnd=int(hwnd),
        cursor_capture=False,
        draw_border=False,
        minimum_update_interval=max(1, int(1000 / max(args.fps, 0.1))),
    )
    t0 = time.perf_counter()

    @cap.event
    def on_frame_arrived(frame, capture_control):  # noqa: ANN001
        buf = frame.frame_buffer
        if buf is None or buf.size == 0:
            return
        bgr = np.ascontiguousarray(buf[:, :, :3])
        t = time.perf_counter()
        box = finder.update(bgr)
        ms.append((time.perf_counter() - t) * 1000)
        frames.append(bgr)
        boxes.append(box)
        n = len(frames)
        scored = getattr(finder, "_last_scores", [])
        if scored:
            top = ", ".join(f"{s:.3f}@{r[2]}x{r[3]}+{r[0]},{r[1]}" for s, r in scored[:3])
            print(f"[{n:02d}] 候选 {len(scored)} 个：{top}   → {box}")
        else:
            print(f"[{n:02d}] 无候选   → {box}")
        if n >= args.frames or time.perf_counter() - t0 > 30:
            capture_control.stop()

    @cap.event
    def on_closed():  # noqa: ANN202
        pass

    cap.start()

    print(f"\n收到 {len(frames)} 帧，单帧定位中位 {np.median(ms):.2f}ms" if ms else "\n一帧都没收到")
    if not frames:
        return 1

    ok = [b for b in boxes if b is not None]
    if not ok:
        print("[FAIL] 一直没收敛；宫格画面静止时 WGC 不出新帧，让对面动一动")
        return 2

    last = ok[-1]
    print(f"\n最终 ROI：{last}  score={last.score:.3f}  faces={last.faces}  source={last.source}")

    # 稳定性别只看最后一次：连续几帧选到同一格才算稳，来回跳说明打分在打架
    seq = [b.as_tuple() for b in ok[-4:]]
    stable = all(_iou(seq[0], s) > 0.5 for s in seq[1:]) if len(seq) >= 2 else True
    print(f"最近 {len(seq)} 次结果是否稳定：{'是' if stable else '否（打分在打架，需要调权重）'}")

    import cv2

    marked = frames[-1].copy()
    h, w = marked.shape[:2]
    for s, r in getattr(finder, "_last_scores", []):
        x, y, rw, rh = r[0] * int(1), r[1] * int(1), r[2], r[3]
        cv2.rectangle(marked, (x, y), (x + rw, y + rh), (255, 160, 0), 1)
    x, y, bw, bh = last.as_tuple()
    cv2.rectangle(marked, (x, y), (x + bw, y + bh), (0, 0, 255), 2)
    out = Path(args.save)
    if not out.is_absolute():
        out = OUT_DIR / out.name
    out.parent.mkdir(parents=True, exist_ok=True)
    imwrite(out, marked)
    print(f"标注图（蓝框=全部候选，红框=选中）：{out}")
    _ = (h, w)
    return 0 if stable else 3


if __name__ == "__main__":
    raise SystemExit(main())
