# -*- coding: utf-8 -*-
"""机制探针：GenD 在整脸生成上是"没信号"，还是"信号被锐度盖住了"？

已知两条事实：
  1. 1 号实测：真人图做 USM 锐化后 p_fake 从 0.519 掉到 0.227 —— 越锐越被判"真"。
  2. 我这批：SD 生成图比真人明显更锐（lap_var 611 vs 305），可 p 却和真人一样（0.178 vs 0.183）。
若 GenD 真在读生成痕迹，锐度这个"往真拉"的力应该被另一个"往假推"的力抵消；若它根本没读痕迹，
那把生成图糊到真人的清晰度水平，p 应该基本不动。

做法：各取 N 张生成图与真人图，按三个清晰度档（原样 / 匹配对方中位 / 强糊）重测 p。

用法：python tools\probe_blur_match.py --n 60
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

from tools.score_generated import gend_scores, lap_var, load_gend  # noqa: E402

WS = ROOT.parent
PATCH_CSV = WS / "鉴真基线测试" / "结果" / "验收" / "gen-separability-patch.csv"
GEN = WS / "_对话与产物" / "模型" / "gen300"
REAL = WS / "_对话与产物" / "模型" / "real300" / "224"


def imread(p: Path):
    return cv2.imdecode(np.fromfile(str(p), dtype=np.uint8), cv2.IMREAD_COLOR)


def to_rgb224(bgr):
    return cv2.cvtColor(cv2.resize(bgr, (224, 224),
                                   interpolation=cv2.INTER_AREA if max(bgr.shape[:2]) > 224
                                   else cv2.INTER_CUBIC), cv2.COLOR_BGR2RGB)


def blur_to(bgr, target_lap: float) -> np.ndarray:
    """二分找一个高斯 sigma，把 lap_var 压到目标值附近。"""
    lo, hi = 0.0, 4.0
    best, bestd = bgr, abs(lap_var(to_rgb224(bgr)) - target_lap)
    for _ in range(12):
        mid = (lo + hi) / 2
        k = int(2 * round(3 * mid) + 1) or 1
        cand = cv2.GaussianBlur(bgr, (k, k), mid) if mid > 0.02 else bgr
        d = abs(lap_var(to_rgb224(cand)) - target_lap)
        if d < bestd:
            best, bestd = cand, d
        if lap_var(to_rgb224(cand)) > target_lap:
            lo = mid
        else:
            hi = mid
    return best


def usm(img, amount: float = 1.8, sigma: float = 1.2):
    """1 号 12-02 用的锐化参数：USM 1.8 / σ1.2。"""
    blur = cv2.GaussianBlur(img, (0, 0), sigma)
    return cv2.addWeighted(img, 1 + amount, blur, -amount, 0)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=60)
    ap.add_argument("--batch", type=int, default=8)
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    rows = list(csv.DictReader(open(PATCH_CSV, encoding="utf-8-sig")))
    gen_files = [r["file"] for r in rows if r["label"] == "gen" and r["p_genD"]][: args.n]
    real_files = [r["file"] for r in rows if r["label"] == "real" and r["p_genD"]][: args.n]
    sess, prov = load_gend()
    print(f"GenD 后端 {prov}；gen {len(gen_files)} / real {len(real_files)}")

    def run(imgs):
        out = []
        for i in range(0, len(imgs), args.batch):
            out += [float(v) for v in gend_scores(sess, imgs[i : i + args.batch])]
        return np.array(out)

    gen_imgs = [imread(GEN / f) for f in gen_files]
    real_imgs = [imread(REAL / f) for f in real_files]
    lap_g = np.median([lap_var(to_rgb224(im)) for im in gen_imgs])
    lap_r = np.median([lap_var(to_rgb224(im)) for im in real_imgs])
    print(f"lap_var 中位：gen {lap_g:.0f} / real {lap_r:.0f}")

    res = {}
    res["gen_原样"] = run([to_rgb224(im) for im in gen_imgs])
    res["gen_糊到真人水平"] = run([to_rgb224(blur_to(im, lap_r)) for im in gen_imgs])
    res["gen_强糊(sigma2)"] = run([to_rgb224(cv2.GaussianBlur(im, (11, 11), 2.0)) for im in gen_imgs])
    res["real_原样"] = run([to_rgb224(im) for im in real_imgs])
    res["real_USM锐化(1.8/1.2)"] = run([to_rgb224(usm(im)) for im in real_imgs])

    print(f"\n{'条件':<22}{'n':>5}{'中位':>9}{'均值':>9}{'p95':>9}")
    for k, v in res.items():
        print(f"{k:<22}{len(v):>5}{np.median(v):>9.4f}{v.mean():>9.4f}{np.percentile(v, 95):>9.4f}")

    a, b = res["gen_原样"], res["gen_糊到真人水平"]
    c, d = res["real_原样"], res["real_USM锐化(1.8/1.2)"]
    print(f"\n[读数] 生成图糊到真人清晰度：p 中位 {np.median(a):.4f} → {np.median(b):.4f}"
          f"（{np.median(b) - np.median(a):+.4f}）")
    print(f"[读数] 真人图提到生成清晰度：p 中位 {np.median(c):.4f} → {np.median(d):.4f}"
          f"（{np.median(d) - np.median(c):+.4f}）")
    gap0 = np.median(a) - np.median(c)
    gap1 = np.median(b) - np.median(d)
    print(f"[结论] 等清晰度后 gen-real 间隔 {gap0:+.4f} → {gap1:+.4f}")

    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.writer(fh)
            w.writerow(["condition", "n", "median", "mean", "p95"])
            for k, v in res.items():
                w.writerow([k, len(v), round(float(np.median(v)), 4),
                            round(float(v.mean()), 4), round(float(np.percentile(v, 95)), 4)])
        print(f"[写出] {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
