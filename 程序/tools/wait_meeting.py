"""盯着腾讯会议窗口：一旦出现可抓取的窗口就报出来（给"提醒我打开会议"用）。

为什么需要它：
    会议进程在跑、窗口最小化时，`enum_windows()` 会把它过滤掉（最小化/cloaked 的
    窗口 WGC 抓不到），于是"有没有窗口可抓"和"进程在不在"是两件事。
    这个脚本只做一件事：等到可抓窗口出现，把 hwnd 与矩形打出来，让后续命令直接可用。

跑法：
    python tools\\wait_meeting.py --timeout-min 15
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tools.probe_windows import enum_windows  # noqa: E402


def meeting_windows():
    out = []
    for w in enum_windows():
        title = w.title or ""
        exe = (w.exe or "").lower()
        if "wemeet" in exe or "腾讯会议" in title or "Meeting" in title and "wemeet" in exe:
            out.append(w)
    # 主会议窗优先：标题里通常是「xxx的会议」/「快速会议」，悬浮条只有 200 多像素宽
    out.sort(key=lambda w: (w.rect[2] - w.rect[0]) * (w.rect[3] - w.rect[1]), reverse=True)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--timeout-min", type=float, default=15.0)
    ap.add_argument("--interval", type=float, default=3.0)
    args = ap.parse_args()

    deadline = time.time() + args.timeout_min * 60
    print(f"等待腾讯会议窗口（最多 {args.timeout_min:g} 分钟，每 {args.interval:g}s 看一次）…", flush=True)

    last_note = ""
    while time.time() < deadline:
        wins = meeting_windows()
        if wins:
            w = wins[0]
            print("\n[OK] 找到可抓窗口：", flush=True)
            for ww in wins:
                x0, y0, x1, y1 = ww.rect
                mark = " ← 主会议窗（建议用它）" if ww is w else ""
                print(f"  hwnd={ww.hwnd}  {ww.title!r}  {ww.exe}  {x1 - x0}x{y1 - y0}{mark}", flush=True)
            return 0
        note = "进程在、但没有可抓窗口（大概最小化了）" if _has_proc() else "会议没在跑"
        if note != last_note:
            print(f"  …{note}", flush=True)
            last_note = note
        time.sleep(args.interval)

    print("[TIMEOUT] 到时间还没等到窗口", flush=True)
    return 1


def _has_proc() -> bool:
    try:
        import subprocess

        r = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq WeMeetApp.exe", "/NH"],
            capture_output=True, text=True, timeout=10,
        )
        return "WeMeetApp.exe" in (r.stdout or "")
    except Exception:
        return False


if __name__ == "__main__":
    raise SystemExit(main())
