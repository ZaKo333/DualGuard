"""无脸降帧的行为验证：抓一个没有脸的窗口，看发送是否自动降频。

跑法：
    python tools/probe_no_face_throttle.py --title "声影鉴真" --seconds 12

判定：
- 前几秒按 fps 正常发（找脸阶段）；
- 连续 no_face_frames 帧找不到人像后，`video_throttled` 开始增长，实际发帧率降到 fps/3；
- `stats.source` 末尾出现"未找到人像，已降帧"。
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from client.capture import VideoSource  # noqa: E402
from tools.probe_windows import enum_windows  # noqa: E402


def find_hwnd(substr: str) -> tuple[int, str]:
    cands = [w for w in enum_windows() if substr.lower() in (w.title or "").lower()]
    if not cands:
        raise SystemExit(f"没找到标题含 {substr!r} 的窗口")
    cands.sort(key=lambda w: (w.rect[2] - w.rect[0]) * (w.rect[3] - w.rect[1]), reverse=True)
    return cands[0].hwnd, cands[0].title


async def main_async(args) -> int:
    hwnd, title = find_hwnd(args.title)
    print(f"目标窗口：{title} (hwnd={hwnd})")

    loop = asyncio.get_running_loop()
    q: asyncio.Queue = asyncio.Queue(maxsize=4)
    src = VideoSource(hwnd=hwnd, fps=args.fps, max_width=384, quality=75,
                      no_face_frames=args.no_face_frames, throttle_divisor=3.0)
    src.start(loop, q)

    t0 = time.perf_counter()
    sent = 0
    marks = []
    while time.perf_counter() - t0 < args.seconds:
        try:
            await asyncio.wait_for(q.get(), timeout=0.5)
            sent += 1
        except asyncio.TimeoutError:
            pass
        el = time.perf_counter() - t0
        if not marks or el - marks[-1] >= 2.0:
            marks.append(el)
            print(f"{el:5.1f}s 发帧 {sent:3d} 采集 {src.stats.video_frames:3d} "
                  f"降帧丢 {src.stats.video_throttled:3d} fps={src.stats.video_fps:4.1f} "
                  f"source={src.stats.source!r}")

    src.stop()
    throttled = src.stats.video_throttled
    tail = "已降帧" in src.stats.source
    if args.expect == "no-throttle":
        ok = throttled == 0 and not tail
        verdict = "有脸窗口不该降帧"
    else:
        ok = throttled > 0 and tail
        verdict = "无脸窗口应当降帧"
    print(f"\n结论（{verdict}）：降帧丢弃 {throttled} 帧，source 标记={'有' if tail else '无'} → "
          f"{'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--title", default="声影鉴真")
    ap.add_argument("--seconds", type=float, default=12.0)
    ap.add_argument("--fps", type=float, default=4.0)
    ap.add_argument("--no-face-frames", type=int, default=8)
    ap.add_argument("--expect", choices=["throttle", "no-throttle"], default="throttle",
                    help="抓无脸窗口用 throttle（默认）；抓有人脸的窗口用 no-throttle 反向验证")
    args = ap.parse_args()
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    raise SystemExit(main())
