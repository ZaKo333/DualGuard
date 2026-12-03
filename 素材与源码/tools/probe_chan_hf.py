"""量「色度高频比」能不能分开整脸生成与真人（线上口径）。

背景：3 号用 300 张 SD-Turbo + 300 帧真人测出 `chan_hf` 在原始口径 AUC 0.974、
线上补丁口径 0.782（按 lap_var 分层后 0.707）。这里用**我自己的实现**
（`server/core/spsl.py::evidence`）重算一遍，确认：
  1. 我的定义与他的方向一致（生成 > 真人）；
  2. 线上口径（脸 + 22% 边距、q90、128×128）下还剩下多少分离度；
  3. 定一个阈值，让真人误报≈0。

用法：
    python tools/probe_chan_hf.py --gen-n 120 --real-n 120
"""

from __future__ import annotations

import argparse
import csv
import statistics as st
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from client.facedet import FaceDet  # noqa: E402
from server.core import spsl  # noqa: E402

WS = ROOT.parent
GEN_DIR = WS / "_对话与产物" / "模型" / "gen300"
L0_DIR = WS / "鉴真基线测试" / "视频" / "L0"
OUT_CSV = WS / "鉴真基线测试" / "结果" / "chan_hf-分离度.csv"


def face_patch(bgr: np.ndarray, det: FaceDet, pad_ratio: float = 0.22):
    """裁「人脸 + pad 边距」的原生分辨率补丁（与线上 client/capture.py 同口径）。"""
    faces = det.detect(bgr)
    if not faces:
        return None
    x, y, w, h, _ = max(faces, key=lambda f: f[2] * f[3])
    pad = int(max(w, h) * pad_ratio)
    H, W = bgr.shape[:2]
    x0, y0 = max(0, x - pad), max(0, y - pad)
    x1, y1 = min(W, x + w + pad), min(H, y + h + pad)
    if x1 - x0 < 32 or y1 - y0 < 32:
        return None
    return bgr[y0:y1, x0:x1], min(w, h)


def auc(pos: list[float], neg: list[float]) -> float:
    """P(pos > neg)，并列算 0.5。"""
    if not pos or not neg:
        return float("nan")
    wins = 0.0
    for p in pos:
        for n in neg:
            wins += 1.0 if p > n else (0.5 if p == n else 0.0)
    return wins / (len(pos) * len(neg))


def stratified_auc(pos, neg, cov, bins=4) -> float:
    """按协变量（lap_var）分箱后再算 AUC，用来判断"是不是只看清晰度"。"""
    if not pos or not neg:
        return float("nan")
    allv = pos + neg
    qs = np.quantile(np.array(allv, dtype=np.float32), np.linspace(0, 1, bins + 1))
    total, weight = 0.0, 0
    for i in range(bins):
        lo, hi = qs[i], qs[i + 1]
        sel_p = [p for p, c in zip(pos, cov[0]) if lo <= c <= hi]
        sel_n = [n for n, c in zip(neg, cov[1]) if lo <= c <= hi]
        if len(sel_p) < 3 or len(sel_n) < 3:
            continue
        total += auc(sel_p, sel_n) * (len(sel_p) + len(sel_n))
        weight += len(sel_p) + len(sel_n)
    return total / weight if weight else float("nan")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gen-n", type=int, default=120)
    ap.add_argument("--real-n", type=int, default=120)
    ap.add_argument("--max-side", type=int, default=0,
                    help=">0 时先把图缩到该长边（模拟会议分辨率），默认不缩")
    args = ap.parse_args()

    det = FaceDet()
    rows: list[dict] = []

    gens = sorted(GEN_DIR.glob("g*.png"))[: args.gen_n]
    print(f"生成图 {len(gens)} 张（{GEN_DIR}）")
    for p in gens:
        bgr = cv2.imdecode(np.fromfile(str(p), dtype=np.uint8), cv2.IMREAD_COLOR)
        if bgr is None:
            continue
        if args.max_side:
            bgr = cv2.resize(bgr, (args.max_side, int(bgr.shape[0] * args.max_side / bgr.shape[1])))
        got = face_patch(bgr, det)
        if not got:
            rows.append({"file": p.name, "label": "gen", "note": "no_face"})
            continue
        patch, fpx = got
        ev = spsl.evidence(patch)
        rows.append({"file": p.name, "label": "gen", "face_px": fpx,
                     "chan_hf": ev["chan_hf"], "hf_ratio": ev["hf_ratio"],
                     "lap_var": ev["lap_var"], "note": ""})

    videos = sorted(L0_DIR.glob("L0-real--*-p*.mp4"))
    per_vid = max(4, args.real_n // max(1, len(videos)))
    print(f"真人视频 {len(videos)} 条，每条取 {per_vid} 帧")
    for v in videos:
        cap = cv2.VideoCapture(str(v))
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if total <= 0:
            cap.release()
            continue
        idxs = np.linspace(int(total * 0.15), int(total * 0.85), per_vid).astype(int)
        for i in idxs:
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(i))
            ok, bgr = cap.read()
            if not ok:
                continue
            got = face_patch(bgr, det)
            if not got:
                rows.append({"file": f"{v.name}#{i}", "label": "real", "note": "no_face"})
                continue
            patch, fpx = got
            ev = spsl.evidence(patch)
            rows.append({"file": f"{v.name}#{i}", "label": "real", "face_px": fpx,
                         "chan_hf": ev["chan_hf"], "hf_ratio": ev["hf_ratio"],
                         "lap_var": ev["lap_var"], "note": ""})
        cap.release()

    ok = [r for r in rows if r.get("chan_hf") is not None and np.isfinite(r["chan_hf"])]
    gen = [r for r in ok if r["label"] == "gen"]
    real = [r for r in ok if r["label"] == "real"]
    print(f"\n有效样本：生成 {len(gen)} / 真人 {len(real)}（无脸或异常 {len(rows) - len(ok)}）")
    if len(gen) < 5 or len(real) < 5:
        print("[放弃] 样本太少，不下结论")
        return 2

    def stat(name: str) -> None:
        g = [r[name] for r in gen]
        r_ = [r[name] for r in real]
        a = auc(g, r_)
        sa = stratified_auc(g, r_, (g, r_))
        print(f"{name:10s} 真人 中位 {st.median(r_):.4f} p95 {np.quantile(r_, 0.95):.4f} "
              f"max {max(r_):.4f} | 生成 中位 {st.median(g):.4f} "
              f"p25 {np.quantile(g, 0.25):.4f} | AUC {a:.4f} 分层后 {sa:.4f}")

    print()
    for name in ("chan_hf", "hf_ratio", "lap_var"):
        stat(name)

    # 阈值：取真人 max 与生成 p25 之间的空隙；没有空隙就退到真人 p99
    r_vals = sorted(r["chan_hf"] for r in real)
    g_vals = sorted(r["chan_hf"] for r in gen)
    r_max = r_vals[-1]
    g_p25 = float(np.quantile(g_vals, 0.25))
    thr = round((r_max + g_p25) / 2, 4) if g_p25 > r_max else round(float(np.quantile(r_vals, 0.99)), 4)
    hit = sum(1 for v in g_vals if v >= thr)
    fp = sum(1 for v in r_vals if v >= thr)
    print(f"\n建议阈值 chan_hf >= {thr}：生成命中 {hit}/{len(g_vals)} = {hit/len(g_vals):.1%}，"
          f"真人误报 {fp}/{len(r_vals)}")

    OUT_CSV.parent.mkdir(parents=True, exist_ok=True)
    with OUT_CSV.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["file", "label", "face_px", "chan_hf",
                                          "hf_ratio", "lap_var", "note"])
        w.writeheader()
        w.writerows(rows)
    print(f"明细 → {OUT_CSV}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
