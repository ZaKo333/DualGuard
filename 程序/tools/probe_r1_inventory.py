# -*- coding: utf-8 -*-
"""给 R1 目录里的每个 mp4 出一张体检表：分辨率/帧率/时长/人脸像素/平坦区高频 hfr。

R1 是"手机对着显示器拍"的样本（用户 2026-12-01 录制），文件名是哈希，先看内容再决定
要不要按 `R1-recapture-phone-NN_screen.mp4` 改名归档。
"""
from __future__ import annotations

import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from client.facedet import FaceDet  # noqa: E402
from server.core.recapture import flat_hf_ratio  # noqa: E402
from tools.probe_screen_vs_digital import face_patch  # noqa: E402

R1 = ROOT.parent / "鉴真基线测试" / "视频" / "R1"


def main() -> int:
    det = FaceDet()
    rows = []
    for p in sorted(R1.glob("*.mp4")):
        cap = cv2.VideoCapture(str(p))
        fps = cap.get(cv2.CAP_PROP_FPS) or 0.0
        n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        hfrs, faces = [], []
        i = 0
        while i < n and len(hfrs) < 10:
            ok, fr = cap.read()
            if not ok:
                break
            if i % max(1, int(round((fps or 30) / 2.0))) == 0:
                patch = face_patch(fr, det)
                if patch is not None:
                    hfrs.append(flat_hf_ratio(patch))
                    faces.append(min(patch.shape[:2]))
            i += 1
        cap.release()
        if not hfrs:
            rows.append((p.name, f"{w}x{h}", fps, n / fps if fps else 0, 0, None, None))
            continue
        rows.append((p.name, f"{w}x{h}", fps, n / fps if fps else 0,
                     int(np.median(faces)), float(np.median(hfrs)), (min(hfrs), max(hfrs))))
    print(f"{'文件':<36}{'分辨率':<12}{'fps':>6}{'秒':>7}{'脸px':>6}{'hfr中位':>9}{'区间':>16}")
    for name, res, fps, sec, face, med, rng in sorted(rows, key=lambda r: (r[5] or -1)):
        rng_s = f"{rng[0]:.3f}~{rng[1]:.3f}" if rng else "-"
        med_s = f"{med:.4f}" if med is not None else "无脸"
        print(f"{name:<36}{res:<12}{fps:>6.1f}{sec:>7.1f}{face:>6}{med_s:>9}{rng_s:>16}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
