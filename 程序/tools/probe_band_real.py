"""扫真人视频，把落在指定补丁尺寸区间里的**原生帧**挑出来，交给生成人脸判定头打分。

目的：线上 200–300px 档的阈值现在是 `+4.0`，但当初只有 4 帧依据（b05 一段视频里
正好压到 208/210px 的那几帧）。这个脚本把现有真人素材全扫一遍，把这一档的样本
从"4 帧"扩到"几十帧"，再决定阈值要不要改。

与 `verify_demo_assets.py` 完全同口径：FaceDet(0.6) → 人脸框 + 22% 边距 → 原生尺寸补丁
→ `generated_head.analyze()`。不做任何缩放，因为"缩小/放大"本身会改分数分布
（3号 的交界档实验：90→160 放大后生成图分数掉 7 分）。

用法：
    python tools\\probe_band_real.py --band 200 300
    python tools\\probe_band_real.py --band 200 300 --fps 2 --out out/band_real.csv
"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "server"))

from client.facedet import FaceDet  # noqa: E402
from server.core import spsl  # noqa: E402
from server.core.face import generated_head  # noqa: E402

VIDEO_DIRS = [
    ROOT.parent / "鉴真基线测试" / "视频" / "L0",
    ROOT.parent / "鉴真基线测试" / "视频" / "B",
    ROOT.parent / "鉴真基线测试" / "视频" / "R0",
]


def videos() -> list[Path]:
    out: list[Path] = []
    for d in VIDEO_DIRS:
        if d.is_dir():
            out += sorted(d.glob("*.mp4"))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--band", nargs=2, type=int, default=[200, 300],
                    help="补丁短边的区间 [lo, hi)")
    ap.add_argument("--fps", type=float, default=2.0, help="抽帧频率")
    ap.add_argument("--out", default=str(ROOT / "out" / "band_real.csv"))
    args = ap.parse_args()

    lo, hi = args.band
    generated_head.autoload("enforce")
    det = FaceDet(score_thr=0.6)

    rows: list[dict] = []
    for vp in videos():
        cap = cv2.VideoCapture(str(vp.resolve()))  # 中文路径：先 resolve，再不行就用 fromfile
        if not cap.isOpened():
            print(f"[skip] 打不开 {vp.name}", flush=True)
            continue
        fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
        step = max(1, int(round(fps / args.fps)))
        idx = 0
        hit = 0
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            if idx % step:
                idx += 1
                continue
            idx += 1
            boxes = det.detect(frame) or []
            if not boxes:
                continue
            x, y, w, h, _c = max(boxes, key=lambda b: b[2] * b[3])
            pad = int(max(w, h) * 0.22)
            x0, y0 = max(0, x - pad), max(0, y - pad)
            x1, y1 = min(frame.shape[1], x + w + pad), min(frame.shape[0], y + h + pad)
            patch = np.ascontiguousarray(frame[y0:y1, x0:x1])
            px = int(min(patch.shape[:2]))
            if not (lo <= px < hi):
                continue
            lap = float(spsl.evidence(patch).get("lap_var") or 0.0)
            g = generated_head.analyze(patch)
            hit += 1
            rows.append({
                "video": vp.stem, "frame": idx, "patch_px": px,
                "lap_var": round(lap, 1),
                "score": None if g.get("score") is None else round(float(g["score"]), 3),
                "state": g.get("state"),
            })
        cap.release()
        print(f"{vp.name}: 抽到 {hit} 帧落在 [{lo},{hi})", flush=True)

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    cols = ["video", "frame", "patch_px", "lap_var", "score", "state"]
    with out.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)

    print("-" * 78, flush=True)
    scored = [r for r in rows if r["score"] is not None]
    if not scored:
        print(f"[空] [{lo},{hi}) 区间里没有可用样本（{len(rows)} 帧有分？）", flush=True)
        return 1
    vals = sorted(r["score"] for r in scored)
    n = len(vals)
    p = lambda q: vals[min(n - 1, int(q * n))]  # noqa: E731
    print(f"样本 {n} 帧（{len({r['video'] for r in scored})} 段视频）；"
          f"补丁 {min(r['patch_px'] for r in scored)}~{max(r['patch_px'] for r in scored)}px", flush=True)
    print(f"真人分 中位 {p(0.5):+.2f} / p90 {p(0.9):+.2f} / p99 {p(0.99):+.2f} / **max {vals[-1]:+.2f}**",
          flush=True)
    for t in (2.0, 3.0, 3.7, 4.0, 4.5, 5.0):
        over = sum(1 for v in vals if v >= t)
        print(f"  阈值 {t:+.1f} → 真人误报 {over}/{n}（{over / n:.1%}）", flush=True)
    print(f"明细 {out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
