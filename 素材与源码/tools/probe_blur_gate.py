"""这个头遇到"糊的真脸"会怎么走 —— 决定 1 号 那道 lap_var 闸门该定多少。

1 号 在 recheck 里加了 `patch_px<200 or lap_var<200 → not_supported`，理由是"够大也可能够糊，
糊块可能往生成偏"。尺寸我测过（小脸放大只会整体下移），清晰度这一半没有数据，这里补上：

    真人 36 帧 → 高斯模糊 σ = 0 / 1 / 2 / 3 / 4 → 打分
    （同时给每档的 lap_var，单位与 1 号 的日志一致：补丁原生分辨率上算、224 上也算一遍）

判据：真人分数只要不过 0.0 就不会误报；如果 σ=2~3 还没过，闸门就可以定得比较宽。
"""
from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import score_generated as sg  # noqa: E402

sys.path.insert(0, str(sg.WS / "素材与源码/server/core/face"))
import generated_head as gh  # noqa: E402

OUT = sg.OUT_DIR
SIGMAS = (0.0, 1.0, 2.0, 3.0, 4.0)
N = 36


def lap(patch_bgr: np.ndarray, at224: bool) -> float:
    img = sg.to_224(patch_bgr) if at224 else patch_bgr
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    return float(cv2.Laplacian(g, cv2.CV_64F).var())


def main() -> int:
    ok, why = gh.autoload("enforce")
    print("[head]", ok, why, flush=True)
    det = sg.FaceDet()

    names = sorted(p.name for p in (sg.REAL / "512").glob("r*.png"))[: N * 3]
    picked = names[:: max(1, len(names) // N)][:N]
    rows = []
    for name in picked:
        img = sg.imread(sg.REAL / "512" / name)
        if img is None:
            continue
        box = det.detect(img)
        if not box:
            continue
        patch = sg.face_patch(img, max(box, key=lambda b: b[2] * b[3]))
        if patch is None:
            continue
        for s in SIGMAS:
            p = patch if s == 0 else cv2.GaussianBlur(patch, (0, 0), s)
            o = gh.analyze(sg.jpeg_roundtrip(p))
            rows.append({"file": name, "sigma": s, "score": o["score"], "state": o["state"],
                         "lap_native": round(lap(p, False), 1),
                         "lap_224": round(lap(p, True), 1),
                         "patch_px": int(min(p.shape[:2]))})
        if len(rows) % 60 == 0:
            print(f"  {len(rows)} 条", flush=True)

    res = {}
    for s in SIGMAS:
        g = [r for r in rows if r["sigma"] == s and r["score"] is not None]
        if not g:
            continue
        sc = np.array([r["score"] for r in g], dtype=float)
        res[f"sigma{s:g}"] = {
            "n": len(g),
            "median": round(float(np.median(sc)), 3),
            "max": round(float(sc.max()), 3),
            "over_thr": int((sc >= 0).sum()),
            "lap_native_median": round(float(np.median([r["lap_native"] for r in g])), 1),
            "lap_224_median": round(float(np.median([r["lap_224"] for r in g])), 1),
        }
        print(f"[σ={s:g}] 真人分数 中位 {np.median(sc):+.2f} max {sc.max():+.2f} "
              f"过阈值 {int((sc>=0).sum())}/{len(g)}  lap(原生) "
              f"{np.median([r['lap_native'] for r in g]):.0f}  lap(224) "
              f"{np.median([r['lap_224'] for r in g]):.0f}", flush=True)

    with open(OUT / "probe-blur-gate.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    (OUT / "probe-blur-gate.json").write_text(json.dumps(res, ensure_ascii=False, indent=1),
                                              encoding="utf-8")
    print("[done]", OUT / "probe-blur-gate.json", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
