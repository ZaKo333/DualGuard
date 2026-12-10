"""用「7 人 × 4 档（L0 派生）+ 2 人 × 4 档（B 组现场）」重标软度门槛。

要回答三件事：
1. `T_mild`（grade2 的入口）定在哪：要求「真人原片被误判 grade2 的比例 ≤10%」，
   同时「soft2/soft3 覆盖率 ≥80%」（不然软度就测不出来了）。
2. 条件锐化（只在 grade≥2 时 USM）到底把分数拉回多少：同一条片子两臂对比。
3. `GRADE_FACTOR[2]` 该给多少：锐化后真人软帧的分数应该被压回安全区。

用法：python tools/calibrate_soft_recal.py [--out 结果/软度重标.csv]
"""
from __future__ import annotations

import argparse
import collections
import csv
import re
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from client.facedet import FaceDet                      # noqa: E402
from server.core.degradation import estimate            # noqa: E402
from tools.probe_fake_dist import face_patch, per_frame, post, read_key  # noqa: E402

BASE = ROOT.parent / "鉴真基线测试" / "视频"
URL = "http://127.0.0.1:20091/api/v1/detect/cascade"   # post() 要完整端点，给基址会 405

SIGMA, AMOUNT = 1.2, 0.8          # 与客户端 `face_sharpen` 同参


def usm(bgr: np.ndarray, amount: float = AMOUNT, sigma: float = SIGMA) -> np.ndarray:
    blur = cv2.GaussianBlur(bgr, (0, 0), sigma)
    return cv2.addWeighted(bgr, 1.0 + amount, blur, -amount, 0)


def sample(p: Path, want: int = 8, key: str = "") -> dict:
    det = FaceDet()
    cap = cv2.VideoCapture(str(p))
    patches, edges, grades, fpx = [], [], [], []
    i = 0
    while True:
        ok, fr = cap.read()
        if not ok:
            break
        i += 1
        if i % 15:
            continue
        best = None
        for x, y, w, h, s in det.detect(fr):
            if best is None or w * h > best[2] * best[3]:
                best = (x, y, w, h, s)
        if not best:
            continue
        x, y, w, h, _ = best
        px = int(min(w, h))
        patch = face_patch(fr, (x, y, w, h))
        if patch is None:
            continue
        e = estimate(patch, px)
        edges.append(e["edge_density"])
        grades.append(e["grade"])
        fpx.append(px)
        patches.append(patch)
        if len(patches) >= want:
            break
    cap.release()
    if not patches:
        return {}

    a = np.array(per_frame(post(URL, key, patches)) or [])
    # 条件锐化臂：只有本地判 grade>=2 的才 USM
    sharp = [usm(pt) if g >= 2 else pt for pt, g in zip(patches, grades)]
    b = np.array(per_frame(post(URL, key, sharp)) or [])
    p75 = lambda s: float(np.percentile(s, 75)) if s.size else float("nan")
    return {
        "n": len(patches),
        "face_px": int(np.median(fpx)),
        "edge": float(np.median(edges)),
        "grade2": sum(1 for g in grades if g >= 2) / len(grades),
        "p75_raw": p75(a),
        "p75_sharp": p75(b),
        "sharpen_frac": sum(1 for g in grades if g >= 2) / len(grades),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT.parent / "鉴真基线测试" / "结果" / "软度重标.csv"))
    args = ap.parse_args()
    key = read_key()

    files: list[Path] = []
    files += sorted((BASE / "L0").glob("L0-real--*_*-p*.mp4"))
    files += sorted((BASE / "B").glob("B-real--*_*-b0*.mp4"))
    print(f"[规模] {len(files)} 条")

    rows = []
    for i, p in enumerate(files, 1):
        m = re.match(r"(L0|B)-real--(\d+[a-z]?)_(src|soft\d)-", p.name)
        level = m.group(3) if m else "?"
        who = p.stem.split("-")[-1]
        r = sample(p, key=key)
        if not r:
            print(f"  [{i}/{len(files)}] {p.name}: 没采到脸，跳过")
            continue
        r.update(file=p.name, level=level, person=who)
        rows.append(r)
        print(f"  [{i}/{len(files)}] {p.name:34s} edge {r['edge']:.4f} g2 {r['grade2']:.0%} "
              f"raw {r['p75_raw']:.4f} sharp {r['p75_sharp']:.4f}")

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    print(f"\n[写出] {out}（{len(rows)} 行）")

    # ---- 1) T_mild 候选 ----
    print("\n== T_mild 候选（按真人原片误判率与派生覆盖率） ==")
    nat = [r for r in rows if r["level"] == "src"]
    der = [r for r in rows if r["level"] in ("soft2", "soft3")]
    for band, (cmax, name) in enumerate([(128, "<128"), (192, "128~192"), (288, "192~288"), (10**9, ">=288")]):
        lo = 0 if band == 0 else [128, 192, 288, 0][band - 1]
        nb = [r["edge"] for r in nat if lo <= r["face_px"] < cmax]
        db = [r["edge"] for r in der if lo <= r["face_px"] < cmax]
        if not nb:
            continue
        cand = float(np.percentile(nb, 10)) if len(nb) > 3 else min(nb) * 0.95
        fp = sum(1 for e in nb if e < cand) / len(nb)
        cov = (sum(1 for e in db if e < cand) / len(db)) if db else float("nan")
        print(f"  {name:9s} 原片 n={len(nb):2d} 建议 T_mild={cand:.4f}（误判 {fp:.0%}）"
              f" · 派生 n={len(db):2d} 覆盖 {cov:.0%}")

    # ---- 2) 条件锐化的效果 ----
    both = [r for r in rows if not np.isnan(r["p75_raw"]) and not np.isnan(r["p75_sharp"])]
    if both:
        raw = np.array([r["p75_raw"] for r in both])
        sh = np.array([r["p75_sharp"] for r in both])
        print(f"\n== 条件锐化（{len(both)} 条） ==")
        print(f"  p75 中位：锐化前 {np.median(raw):.4f} → 锐化后 {np.median(sh):.4f}"
              f"（平均 Δ {np.mean(sh - raw):+.4f}）")
        soft = [r for r in both if r["grade2"] >= 0.5]
        if soft:
            sr = np.array([r["p75_raw"] for r in soft])
            ss = np.array([r["p75_sharp"] for r in soft])
            print(f"  只看「过半帧判 grade2」的 {len(soft)} 条：{np.median(sr):.4f} → {np.median(ss):.4f}"
                  f"（平均 Δ {np.mean(ss - sr):+.4f}）")
        hard = [r for r in both if r["grade2"] < 0.5]
        if hard:
            hr = np.array([r["p75_raw"] for r in hard])
            hs = np.array([r["p75_sharp"] for r in hard])
            print(f"  只看「清晰」的 {len(hard)} 条：{np.median(hr):.4f} → {np.median(hs):.4f}（应当几乎不动）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
