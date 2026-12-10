"""量一下频域四特征在"真人 / 翻拍屏摄"上的分布——先看得开不开，再谈融合。

用法：
  python tools/probe_spsl.py --clips "..\鉴真基线测试\视频\L0\*.mp4" --label real
  python tools/probe_spsl.py --clips "..\鉴真基线测试\视频\R0\*.mp4" --label recapture

判读规则（写死，避免看脸色）：
  两组的中位数差异 < 15%（相对）→ 这个特征没希望，不要进融合。
"""

from __future__ import annotations

import argparse
import glob
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from client.facedet import FaceDet  # noqa: E402
from server.core.spsl import FEATURE_NAMES, features  # noqa: E402

PAD_RATIO = 0.22  # 与 client/capture.py 的 face_patch 边距一致


def face_patch(frame: np.ndarray, det: FaceDet) -> np.ndarray | None:
    """裁"脸 + 22% 边距"补丁，与线上送检的口径保持一致。"""
    boxes = det.detect(frame)
    if not boxes:
        return None
    # FaceDet 返回 [(x, y, w, h, score), ...]，取面积最大的那张脸
    x, y, w, h, _ = max(boxes, key=lambda b: b[2] * b[3])
    pad = int(max(w, h) * PAD_RATIO)
    x0, y0 = max(0, x - pad), max(0, y - pad)
    x1, y1 = min(frame.shape[1], x + w + pad), min(frame.shape[0], y + h + pad)
    if x1 - x0 < 32 or y1 - y0 < 32:
        return None
    return frame[y0:y1, x0:x1]


def scan(path: Path, det: FaceDet, step: int, limit: int) -> list[dict[str, float]]:
    cap = cv2.VideoCapture(str(path))
    rows: list[dict[str, float]] = []
    i = 0
    while len(rows) < limit:
        ok, frame = cap.read()
        if not ok:
            break
        if i % step == 0:
            patch = face_patch(frame, det)
            if patch is not None:
                rows.append(features(patch))
        i += 1
    cap.release()
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--clips", required=True, help="mp4 通配符")
    ap.add_argument("--label", required=True)
    ap.add_argument("--step", type=int, default=6, help="每 N 帧取一帧")
    ap.add_argument("--limit", type=int, default=40, help="每条最多取多少帧")
    args = ap.parse_args()

    paths = [Path(p) for p in sorted(glob.glob(args.clips))]
    if not paths:
        print(f"[FAIL] 没匹配到视频：{args.clips}")
        return 2

    det = FaceDet()
    all_rows: list[dict[str, float]] = []
    for p in paths:
        rows = scan(p, det, args.step, args.limit)
        if not rows:
            print(f"[warn] {p.name}: 没检测到人脸，跳过")
            continue
        med = {k: float(np.median([r[k] for r in rows])) for k in FEATURE_NAMES}
        all_rows.extend(rows)
        print(f"{p.name:44s} n={len(rows):3d}  " + "  ".join(f"{k.split('_')[0]}={med[k]:+.3f}" for k in FEATURE_NAMES))

    if not all_rows:
        print("[FAIL] 全部无有效帧")
        return 2

    print(f"\n=== {args.label} 汇总 n={len(all_rows)} ===")
    for k in FEATURE_NAMES:
        vals = np.array([r[k] for r in all_rows])
        print(f"{k:20s} 中位 {np.median(vals):+.4f}  均值 {vals.mean():+.4f}  p10 {np.percentile(vals,10):+.4f}  p90 {np.percentile(vals,90):+.4f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
