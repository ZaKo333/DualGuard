"""对比"上传前轻锐化"对真假样本分数的整体影响（A/B，不改线上默认）。

为什么要有这个脚本：2026-12-01 发现真人被报到 0.88~0.91，而那几条画面同时被判
"重度平滑"（edge_density 0.041 vs 阈值 0.0645）。单独试了几条片子，锐化后真人
从 0.690→0.233、0.455→0.221，假视频几乎不动（0.958→0.927）。方向看起来对，
但那是 3+3 条的小样本，必须全量核对才能改默认值——上一次"换量尺没换刻度"
就是这么踩进去的。

做法：对每条片子取 8 帧（等间隔），人脸 +22% 边距的原生补丁，分别送
`native` 与 `sharp(USM 1.8/-0.8, sigma 1.2)` 两种版本，记 p75，最后按类别
（L0 真人 / 假视频）出中位与 AUC。

用法：
    python tools/ab_face_sharpen.py --out "..\鉴真基线测试\结果\ab_face_sharpen.csv"
    python tools/ab_face_sharpen.py --fake-limit 40     # 假样本抽 40 条，跑得快些
"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from tools.probe_fake_dist import post, read_key  # noqa: E402
from tools.probe_face_variants import v_native, v_sharp  # noqa: E402

BASE = Path(__file__).resolve().parents[2]
VIDEO = BASE / "鉴真基线测试" / "视频"
GEN_URL = "http://127.0.0.1:20091/api/v1/detect/cascade"


def _crop(img, box):
    x, y, w, h = (int(v) for v in box)
    H, W = img.shape[:2]
    x, y = max(0, min(x, W - 1)), max(0, min(y, H - 1))
    w, h = min(w, W - x), min(h, H - y)
    return img[y:y + h, x:x + w]


def patches_of(path: Path, n: int = 8):
    from client.facedet import FaceDet

    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        return []
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0) or 300
    det = FaceDet()
    out = []
    for i in range(n):
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(total * (i + 0.5) / n))
        ok, frame = cap.read()
        if not ok:
            continue
        faces = det.detect(frame)
        if not faces:
            continue
        fx, fy, fw, fh, _ = max(faces, key=lambda f: f[2] * f[3])
        pad = int(max(fw, fh) * 0.22)
        p = _crop(frame, (fx - pad, fy - pad, fw + 2 * pad, fh + 2 * pad))
        if p.size:
            out.append((p, int(min(fw, fh))))
    cap.release()
    return out


def p75(frames, key: str, fn):
    resp = post(GEN_URL, key, [fn(f) for f in frames])
    stages = (resp.get("data") or {}).get("stages") or {}
    vals = []
    for name in ("heavy", "light"):
        for v in (stages.get(name) or {}).get("per_frame") or []:
            try:
                vals.append(float(v))
            except (TypeError, ValueError):
                pass
    if not vals:
        return float("nan")
    vals.sort()
    return vals[min(len(vals) - 1, int(len(vals) * 0.75))]


def auc(pos: list[float], neg: list[float]) -> float:
    """P(真样本分数 > 假样本分数)，并列算 0.5。pos=假视频，neg=真人。"""
    if not pos or not neg:
        return float("nan")
    s = 0.0
    for a in pos:
        for b in neg:
            s += 1.0 if a > b else (0.5 if a == b else 0.0)
    return s / (len(pos) * len(neg))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(BASE / "鉴真基线测试" / "结果" / "ab_face_sharpen.csv"))
    ap.add_argument("--fake-limit", type=int, default=0, help="0=全部假样本")
    ap.add_argument("--frames", type=int, default=8)
    args = ap.parse_args()

    key = read_key()
    jobs: list[tuple[str, str, Path]] = []
    for p in sorted((VIDEO / "L0").glob("*.mp4")):
        jobs.append(("real", p.stem.split("_")[-1], p))
    fakes = sorted((VIDEO / "AI视频").rglob("*.mp4"))
    if args.fake_limit:
        fakes = fakes[:: max(1, len(fakes) // args.fake_limit)][: args.fake_limit]
    for p in fakes:
        jobs.append(("fake", p.parent.name, p))

    rows = []
    for kind, tag, path in jobs:
        ps = patches_of(path, args.frames)
        if not ps:
            print(f"跳过（无脸）{path.name}")
            continue
        frames = [p for p, _ in ps]
        a = p75(frames, key, v_native)
        b = p75(frames, key, v_sharp)
        rows.append({"kind": kind, "tag": tag, "file": path.name,
                     "face_px": ps[0][1], "p75_native": a, "p75_sharp": b,
                     "d": b - a})
        print(f"{kind:4} {tag:14} {path.name[:40]:40} native={a:.3f} sharp={b:.3f} Δ={b-a:+.3f}")

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    reals = [r for r in rows if r["kind"] == "real"]
    fakes = [r for r in rows if r["kind"] == "fake"]
    print("\n=== 汇总 ===")
    for name, col in (("native", "p75_native"), ("sharp", "p75_sharp")):
        rv = sorted(r[col] for r in reals if r[col] == r[col])
        fv = sorted(r[col] for r in fakes if r[col] == r[col])
        if not rv or not fv:
            continue
        med = lambda v: v[len(v) // 2]
        print(f"{name:6} 真人 n={len(rv)} 中位 {med(rv):.3f} 最高 {rv[-1]:.3f} | "
              f"假 n={len(fv)} 中位 {med(fv):.3f} | AUC {auc(fv, rv):.4f} | "
              f"真人≥0.70 {sum(1 for x in rv if x >= 0.70)}/{len(rv)}")
    print(f"\nCSV: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
