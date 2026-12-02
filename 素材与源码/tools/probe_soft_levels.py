"""量「同一人不同软度」的 edge_density 与 GenD 分数，用来看软度—分数曲线。

用法：
    python tools/probe_soft_levels.py --glob "B-real--01_*-b01.mp4"
    python tools/probe_soft_levels.py --dir ..\\鉴真基线测试\\视频\\B
"""
from __future__ import annotations

import argparse
import collections
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from client.facedet import FaceDet  # noqa: E402
from server.core.degradation import estimate  # noqa: E402
from tools.probe_fake_dist import face_patch, per_frame, post  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
URL = "http://127.0.0.1:20091/api/v1/detect/cascade"


def read_key() -> str:
    p = ROOT / "secrets.bat"
    if not p.exists():
        return ""
    txt = p.read_text(encoding="gbk", errors="ignore")
    m = re.search(r"RECHECK_KEY\s*=\s*\"?([^\"\r\n]+)", txt)
    return m.group(1).strip() if m else ""


def sample(path: Path, want: int = 8, step: int = 15):
    cap = cv2.VideoCapture(str(path))
    det = FaceDet()
    ed, gs, px, patches = [], [], [], []
    i = 0
    while True:
        ok, fr = cap.read()
        if not ok:
            break
        i += 1
        if i % step:
            continue
        best = None
        for x, y, w, h, s in det.detect(fr):
            if best is None or w * h > best[2] * best[3]:
                best = (x, y, w, h, s)
        if not best:
            continue
        x, y, w, h, _ = best
        patch = face_patch(fr, (x, y, w, h))
        if patch is None:
            continue
        e = estimate(patch, int(min(w, h)))
        ed.append(float(e["edge_density"]))
        gs.append(int(e["grade"]))
        px.append(int(min(w, h)))
        patches.append(patch)
        if len(patches) >= want:
            break
    cap.release()
    return ed, gs, px, patches


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=str(ROOT.parent / "鉴真基线测试" / "视频" / "B"))
    ap.add_argument("--glob", default="*_b01.mp4")
    ap.add_argument("--want", type=int, default=8)
    args = ap.parse_args()

    key = read_key()
    if not key:
        print("[错误] 没读到 SHENYING_RECHECK_KEY（secrets.bat）")
        return 2

    files = sorted(Path(args.dir).glob(args.glob))
    if not files:
        print(f"[提示] {args.dir} 下没有匹配 {args.glob} 的文件")
        return 1

    print(f"{'文件':42s} {'人脸px':>9s} {'edge中位':>9s} {'档位':>16s} {'GenD p75':>9s} {'中位':>7s}")
    for p in files:
        ed, gs, px, patches = sample(p, want=args.want)
        if not patches:
            print(f"{p.name:42s} 没采到人脸")
            continue
        scores = np.array(per_frame(post(URL, key, patches)))
        tag = p.stem[-40:]
        print(f"{tag:42s} {min(px):4d}~{max(px):<4d} {np.median(ed):9.4f} "
              f"{str(dict(collections.Counter(gs))):>16s} "
              f"{np.percentile(scores, 75):9.4f} {np.median(scores):7.4f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
