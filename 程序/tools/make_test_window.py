"""造一个"会动"的测试窗口，用来验证抓取链路真的在拿到新帧。

为什么要它：WGC 在窗口内容不变时本来就不出新帧，拿静态窗口测会误判成"抓不到"。
这个窗口里有动画圆、走动的秒表和随机噪声块，帧间差异稳定 > 0.5，
可以作为可重复的自动化测试靶子（M1 回归测试用它，不必每次都开会议）。

用法：
    python tools/make_test_window.py --seconds 30
然后在另一个终端：
    python tools/probe_capture.py --title "SY-TEST" --seconds 5 --fps 4
"""

from __future__ import annotations

import argparse
import math
import random
import time
from _tcl_ascii import ensure_tcl      # 中文路径下 Tcl 找不到 init.tcl（第四轮 P1-4）

ensure_tcl()

import tkinter as tk  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=30.0)
    ap.add_argument("--title", default="SY-TEST 抓取靶子")
    ap.add_argument("--size", default="640x480")
    args = ap.parse_args()

    root = tk.Tk()
    root.title(args.title)
    root.geometry(args.size)
    w, h = (int(v) for v in args.size.split("x"))
    cv = tk.Canvas(root, width=w, height=h, bg="#101820", highlightthickness=0)
    cv.pack(fill="both", expand=True)

    text_id = cv.create_text(w // 2, 24, fill="#7FE7C4", font=("Consolas", 16), text="t=0.0s")
    cx, cy = w // 2, h // 2
    ball = cv.create_oval(cx - 30, cy - 30, cx + 30, cy + 30, fill="#E4572E", outline="")
    arc = cv.create_arc(40, h - 140, 220, h - 20, start=0, extent=10, fill="#5B8DEF", outline="")
    bars = [cv.create_rectangle(0, 0, 0, 0, fill="#F3C969", outline="") for _ in range(24)]

    t0 = time.perf_counter()

    def tick():
        t = time.perf_counter() - t0
        cv.itemconfig(text_id, text=f"t={t:5.1f}s")
        ang = t * 2.4
        bx = cx + 150 * math.cos(ang)
        by = cy + 90 * math.sin(ang * 1.3)
        cv.coords(ball, bx - 30, by - 30, bx + 30, by + 30)
        cv.itemconfig(arc, extent=(t * 180) % 360)
        for i, r in enumerate(bars):
            v = random.random() * 100 + 10
            x0 = 250 + i * 14
            cv.coords(r, x0, h - 20 - v, x0 + 10, h - 20)
        if t > args.seconds:
            root.destroy()
            return
        root.after(33, tick)

    tick()
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
