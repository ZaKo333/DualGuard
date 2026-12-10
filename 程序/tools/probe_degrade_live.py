"""在真实会议窗口上量退化特征，核两件事：

1. `face_px` 到底是"人脸短边"还是"人脸+边距补丁的短边"（混用会把 91px 的脸报成 131px）；
2. 退化估计该量"脸"还是"补丁"——量补丁时背景/肩膀的硬边缘会把磨皮盖掉，
   量脸时分辨率不够又会被当成磨皮。两种口径都打印，便于选阈值。

用法：
    python tools/probe_degrade_live.py --title Hrgge --n 12
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402

from client.roi import MeetingRoiFinder  # noqa: E402
from server.core import degradation  # noqa: E402
from tools.grab_window import enum_windows, grab  # noqa: E402


def _crop(img: np.ndarray, box) -> np.ndarray:
    x, y, w, h = (int(v) for v in box)
    H, W = img.shape[:2]
    x, y = max(0, min(x, W - 1)), max(0, min(y, H - 1))
    w, h = min(w, W - x), min(h, H - y)
    return img[y:y + h, x:x + w]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--title", default="Hrgge")
    ap.add_argument("--n", type=int, default=10)
    ap.add_argument("--interval", type=float, default=0.4)
    args = ap.parse_args()

    hwnd = 0
    for w in enum_windows():
        if args.title and args.title in (w.title or ""):
            hwnd = w.hwnd
            break
    if not hwnd:
        print(f"未找到窗口 {args.title!r}")
        return 1
    print(f"目标窗口 hwnd={hwnd}")

    finder = MeetingRoiFinder()
    g_face, g_patch = [], []
    for i in range(args.n):
        frame = grab(hwnd)
        if frame is None or frame.size == 0:
            print(f"[{i}] 抓不到窗口")
            return 1
        box = finder.update(frame)
        if box is None or not box.face_box:
            print(f"[{i}] 没定位到人像区/人脸")
            time.sleep(args.interval)
            continue

        roi = _crop(frame, box.as_tuple())
        fx, fy, fw, fh = box.face_box
        fx, fy = fx - box.x, fy - box.y          # 换算到 ROI 内部（客户端也这么做）
        face = _crop(roi, (fx, fy, fw, fh))
        pad = int(max(fw, fh) * 0.22)
        patch = _crop(roi, (fx - pad, fy - pad, fw + 2 * pad, fh + 2 * pad))

        face_px = int(min(face.shape[:2]))
        patch_px = int(min(patch.shape[:2]))
        f_face = degradation.features(face)
        f_patch = degradation.features(patch)
        gf = degradation.grade_of(f_face, face_px)
        gp = degradation.grade_of(f_patch, patch_px)
        g_face.append(gf)
        g_patch.append(gp)
        tc, tm = degradation._thresholds(face_px)  # noqa: SLF001 - 诊断用
        print(f"[{i}] 脸 {face_px}px 补丁 {patch_px}px | 量脸 edge={f_face['edge_density']:.4f} "
              f"hf={f_face['hf_ratio']:.4f} → grade={gf} (T={tc}/{tm}) | "
              f"量补丁 edge={f_patch['edge_density']:.4f} → grade={gp}")
        time.sleep(args.interval)

    if not g_face:
        return 1

    def hist(v):
        arr, cnt = np.unique(np.array(v), return_counts=True)
        return dict(zip(arr.tolist(), cnt.tolist()))

    print("\n== 汇总 ==")
    print("量脸   grade:", hist(g_face))
    print("量补丁 grade:", hist(g_patch))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
