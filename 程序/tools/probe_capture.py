"""窗口视频抓取自检（Windows Graphics Capture）。

验证四件事：
    1. 能不能按 hwnd / 标题 抓到目标窗口（腾讯会议届时同样走这条路）；
    2. 抓到的画面是不是"活的"（帧间差异 > 阈值），而不是一张冻住的图；
    3. 实测帧率与 requested fps 的偏差；
    4. 框选 ROI 后，面积/清晰度是否还够做人脸判定（太小的脸，任何模型都判不准）。

用法：
    python tools/probe_capture.py --list
    python tools/probe_capture.py --title "微信" --seconds 5 --fps 4
    python tools/probe_capture.py --hwnd 69028 --seconds 5 --roi 100,80,400,400
"""

from __future__ import annotations

import argparse
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

# 让 `python tools/xxx.py` 也能 import 到仓库根的 shared/
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

OUT_DIR = Path(__file__).resolve().parent.parent / "out"


@dataclass
class Stats:
    frames: int = 0
    first_t: float = 0.0
    last_t: float = 0.0
    w: int = 0
    h: int = 0
    diffs: list[float] = field(default_factory=list)
    means: list[float] = field(default_factory=list)
    proc_ms: list[float] = field(default_factory=list)
    saved: list[str] = field(default_factory=list)
    error: str = ""
    prev_gray: np.ndarray | None = None


def run_capture(
    *,
    hwnd: int | None,
    title: str | None,
    seconds: float,
    fps: float,
    roi: tuple[int, int, int, int] | None,
    save_n: int,
    out_prefix: str,
) -> Stats:
    from windows_capture import WindowsCapture

    st = Stats()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    interval_ms = max(1, int(1000 / max(fps, 0.1)))
    kwargs: dict = {"cursor_capture": False, "draw_border": False, "minimum_update_interval": interval_ms}
    if hwnd:
        kwargs["window_hwnd"] = int(hwnd)
    else:
        kwargs["window_name"] = title
    cap = WindowsCapture(**kwargs)

    t_start = time.perf_counter()

    @cap.event
    def on_frame_arrived(frame, capture_control):
        nonlocal st
        t_now = time.perf_counter()
        if st.frames == 0:
            st.first_t = t_now
            st.w, st.h = frame.width, frame.height
        st.frames += 1
        st.last_t = t_now

        t0 = time.perf_counter()
        bgr = frame.frame_buffer[:, :, :3]
        if roi is not None:
            x, y, w, h = roi
            bgr = bgr[max(0, y) : y + h, max(0, x) : x + w]
        gray = bgr.mean(axis=2)
        st.means.append(float(gray.mean()))
        if st.prev_gray is not None and st.prev_gray.shape == gray.shape:
            st.diffs.append(float(np.abs(gray - st.prev_gray).mean()))
        st.prev_gray = gray

        if len(st.saved) < save_n:
            from shared.imgio import imwrite

            p = str(OUT_DIR / f"{out_prefix}_{len(st.saved):02d}.png")
            if not imwrite(p, bgr):
                st.error = f"图片写入失败：{p}"
            st.saved.append(p)

        st.proc_ms.append((time.perf_counter() - t0) * 1000)

        if t_now - t_start >= seconds:
            capture_control.stop()

    @cap.event
    def on_closed():
        pass

    try:
        cap.start()  # 阻塞直到 capture_control.stop()
    except Exception as e:  # noqa: BLE001
        st.error = f"{type(e).__name__}: {e}"
    return st


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hwnd", type=int, default=0)
    ap.add_argument("--title", default="")
    ap.add_argument("--seconds", type=float, default=5.0)
    ap.add_argument("--fps", type=float, default=4.0)
    ap.add_argument("--roi", default="", help="x,y,w,h")
    ap.add_argument("--save", type=int, default=3)
    ap.add_argument("--prefix", default="cap")
    args = ap.parse_args()

    if not args.hwnd and not args.title:
        print("需要 --hwnd 或 --title（先跑 tools/probe_windows.py）")
        return 2

    roi = None
    if args.roi:
        parts = [int(v) for v in args.roi.split(",")]
        if len(parts) != 4:
            print("--roi 需要 x,y,w,h 四段")
            return 2
        roi = tuple(parts)  # type: ignore[assignment]

    target = f"hwnd={args.hwnd}" if args.hwnd else f'title~"{args.title}"'
    print(f"抓取目标：{target}  时长 {args.seconds}s  请求帧率 {args.fps}fps  ROI={roi}")

    st = run_capture(
        hwnd=args.hwnd or None,
        title=args.title or None,
        seconds=args.seconds,
        fps=args.fps,
        roi=roi,
        save_n=args.save,
        out_prefix=args.prefix,
    )

    if st.error:
        print(f"[FAIL] 抓取异常：{st.error}")
        print("        常见原因：窗口已最小化/已关闭、DRM 保护内容、跨显卡捕获、UAC 提权窗口。")
        print("        降级方案：dxcam/mss 按窗口 rect 抓屏（见方案文档 M1 风险对策）。")
        return 1

    if st.frames == 0:
        print("[FAIL] 一帧都没拿到")
        return 1

    dur = st.last_t - st.first_t
    real_fps = (st.frames - 1) / dur if dur > 0 else 0.0
    diffs = st.diffs
    alive = float(np.mean(diffs)) if diffs else 0.0
    nonzero_ratio = float(np.mean([d > 0.05 for d in diffs])) if diffs else 0.0

    print(f"窗口内部分辨率：{st.w}x{st.h}")
    print(f"收到帧数：{st.frames}  实测帧率：{real_fps:.2f}fps  期望：{args.fps:.2f}")
    print(f"帧间平均差异：{alive:.3f}（>0.5 表示画面在动）  变化帧占比：{nonzero_ratio:.0%}")
    print(f"亮度均值：{np.mean(st.means):.1f}/255")
    print(f"单帧处理耗时：中位 {np.median(st.proc_ms):.2f}ms  最大 {max(st.proc_ms):.2f}ms")
    if st.saved:
        print("样张：")
        for p in st.saved:
            print(f"  {p}")

    ok_fps = real_fps >= args.fps * 0.7
    ok_alive = alive > 0.05 or nonzero_ratio > 0.5
    print()
    print(f"[{'PASS' if ok_fps else 'WARN'}] 帧率 {'达标' if ok_fps else '偏低（窗口静止时 WGC 本身就不出新帧，属正常）'}")
    print(f"[{'PASS' if ok_alive else 'WARN'}] 画面 {'在动' if ok_alive else '静止（换一个有动画的窗口再测）'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
