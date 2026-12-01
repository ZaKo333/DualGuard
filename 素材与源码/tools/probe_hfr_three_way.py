# -*- coding: utf-8 -*-
"""把 L0 真人直拍也放进同一张表：hfr（脸颊平坦区高频占比）到底能不能分开三类。

三类样本：
  直拍真人       鉴真基线测试/视频/L0/*.mp4
  拍屏（经会议） out/cmp_meeting.png
  数字原图        out/cmp_browser.png
"""
from __future__ import annotations

import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from client.facedet import FaceDet  # noqa: E402
from shared.imgio import imread  # noqa: E402
from tools.probe_screen_vs_digital import face_patch, zones, stats  # noqa: E402

VIDEO = ROOT.parent / "鉴真基线测试" / "视频" / "L0"


def frames(path: Path, n: int = 8, fps: float = 4.0):
    cap = cv2.VideoCapture(str(path))
    src = cap.get(cv2.CAP_PROP_FPS) or 25.0
    step = max(1, int(round(src / fps)))
    out, i = [], 0
    while len(out) < n:
        ok, fr = cap.read()
        if not ok:
            break
        if i % step == 0:
            out.append(fr)
        i += 1
    cap.release()
    return out


def hfr_of(patch: np.ndarray) -> float:
    return float(stats(patch)["hfr"])


def main() -> int:
    det = FaceDet()
    print(f"{'样本':<28}{'补丁宽':>7}{'hfr 中位':>10}{'hfr 区间':>18}")
    rows = []
    for p in sorted(VIDEO.glob("*.mp4"))[:4]:
        vals = []
        for fr in frames(p):
            patch = face_patch(fr, det)
            if patch is not None:
                vals.append(hfr_of(patch))
        if vals:
            rows.append((p.stem, int(np.median([v for v in vals])) if vals else 0,
                         float(np.median(vals)), (min(vals), max(vals))))
    for tag, name in [("拍屏（会议）", "cmp_meeting.png"), ("数字原图（浏览器）", "cmp_browser.png")]:
        img = imread(ROOT / "out" / name)
        patch = face_patch(img, det) if img is not None else None
        if patch is not None:
            v = hfr_of(patch)
            rows.append((tag, patch.shape[1], v, (v, v)))
    for name, w, med, rng in rows:
        print(f"{name:<28}{w:>7}{med:>10.4f}   {rng[0]:.3f}~{rng[1]:.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
