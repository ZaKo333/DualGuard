"""软度计：实时盯会议窗，把「人脸像素 / 边缘密度 / 档位」打成一行行给你看。

为什么要它：靠"录一条 15 秒再量"来调拍摄条件太慢——一次要等 20 多秒才知道
数字。这个脚本每 0.6 秒抓一帧、就在终端里刷新，人可以一边挪位置/一边调
美颜，一边看数字变化，缩到目标区间再开录。

判读（阈值来自 server/core/degradation.py 的 _SIZE_BANDS）：
- 人脸 < 160px  → 分辨率不足，再怎么调也是"像素不够"，不是"软"
- 人脸 >= 160px 且 edge < 本带 T_mild → 这才是我们要的「脸够大但被抹平」

用法：
    python tools/probe_soft_live.py --title Hrgge
    python tools/probe_soft_live.py --title Hrgge --hz 2 --seconds 60
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402

from client.facedet import FaceDet  # noqa: E402
from server.core import degradation  # noqa: E402
from tools.grab_window import enum_windows, grab  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--title", default="Hrgge")
    ap.add_argument("--hz", type=float, default=1.6)
    ap.add_argument("--seconds", type=float, default=0.0, help="0 = 一直跑，Ctrl+C 结束")
    args = ap.parse_args()

    hwnd = 0
    for w in enum_windows():
        if args.title and args.title in (w.title or ""):
            hwnd = w.hwnd
            print(f"[窗口] {w.title}  {w.width}x{w.height}")
            break
    if not hwnd:
        print(f"[错误] 没找到标题含「{args.title}」的窗口")
        return 2

    det = FaceDet()
    interval = 1.0 / max(0.2, args.hz)
    t_end = time.time() + args.seconds if args.seconds else float("inf")
    hist_ed: list[float] = []
    hist_px: list[int] = []

    print("人脸px  edge   档位  判定            （Ctrl+C 结束）")
    print("-" * 66)
    try:
        while time.time() < t_end:
            t0 = time.time()
            img = grab(hwnd)
            if img is None or img.size == 0:
                print("抓不到画面（窗口最小化？）")
                time.sleep(interval)
                continue
            best = None
            for x, y, w, h, s in det.detect(img):
                if best is None or w * h > best[2] * best[3]:
                    best = (x, y, w, h, s)
            if not best:
                print(f"{'--':>6}  {'--':>6}  --    没找到人脸")
            else:
                x, y, w, h, _s = best
                px = int(min(w, h))
                pad = int(max(w, h) * 0.22)
                x0, y0 = max(0, x - pad), max(0, y - pad)
                x1 = min(img.shape[1], x + w + pad)
                y1 = min(img.shape[0], y + h + pad)
                patch = img[y0:y1, x0:x1]
                e = degradation.estimate(patch, px)
                ed, g = float(e["edge_density"]), int(e["grade"])
                hist_ed.append(ed)
                hist_px.append(px)
                if px < 160:
                    verdict = "像素不足（靠太远）"
                elif g >= 2:
                    verdict = "★ 合格：脸够大且被抹平"
                elif g == 1:
                    verdict = "略软，还差一点"
                else:
                    verdict = "太清晰（要再糊一点）"
                print(f"{px:>6}  {ed:.4f}  {g}     {verdict}")
            time.sleep(max(0.0, interval - (time.time() - t0)))
    except KeyboardInterrupt:
        pass

    if hist_ed:
        print("-" * 66)
        print(f"[汇总] n={len(hist_ed)}  人脸 {min(hist_px)}~{max(hist_px)}px  "
              f"edge 中位 {np.median(hist_ed):.4f}  "
              f"(p10 {np.percentile(hist_ed, 10):.4f} / p90 {np.percentile(hist_ed, 90):.4f})")
        good = sum(1 for p in hist_px if p >= 160 and hist_ed[hist_px.index(p)] < 0.07)
        if good:
            print(f"[汇总] 脸≥160px 且 edge<0.07 的帧：{good}/{len(hist_ed)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
