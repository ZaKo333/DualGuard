"""美颜/磨皮会不会把这个头搞坏 —— 真人开美颜是现实里最常见的"像 AI"的场景。

两侧都要看：
    · 真人开美颜 → 会不会被误判成生成（误报）
    · 生成图开美颜 → 还能不能认出来（漏报）

模拟三档（都在肤色遮罩上做，避免把背景一起磨平）：
    L1 轻度  双边滤波 d=7 一次
    L2 中度  双边 d=9 两次 + 提亮 4 灰阶 + USM 0.5
    L3 重度  双边 d=13 三次 + 提亮 8 灰阶 + USM 0.9（手机"美颜 80%"那种）

输出：鉴真基线测试\\结果\\验收\\probe-beauty.json + probe-beauty.csv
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
LEVELS = ("L0", "L1", "L2", "L3")
N_GEN = 120
N_REAL = 120


def skin_mask(bgr: np.ndarray) -> np.ndarray:
    ycc = cv2.cvtColor(bgr, cv2.COLOR_BGR2YCrCb)
    m = cv2.inRange(ycc, np.array([0, 133, 77], np.uint8), np.array([255, 173, 127], np.uint8))
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    return cv2.GaussianBlur(m, (0, 0), 3).astype(np.float32)[..., None] / 255.0


def usm(img: np.ndarray, amount: float) -> np.ndarray:
    blur = cv2.GaussianBlur(img, (0, 0), 1.2)
    return np.clip(img.astype(np.float32) + amount * (img.astype(np.float32) - blur), 0, 255).astype(np.uint8)


def beautify(bgr: np.ndarray, level: str) -> np.ndarray:
    if level == "L0":
        return bgr
    m = skin_mask(bgr)
    if level == "L1":
        sm = cv2.bilateralFilter(bgr, 7, 50, 50)
    elif level == "L2":
        sm = cv2.bilateralFilter(bgr, 9, 75, 75)
        sm = cv2.bilateralFilter(sm, 9, 75, 75)
        sm = np.clip(sm.astype(np.float32) + 4.0, 0, 255).astype(np.uint8)
        sm = usm(sm, 0.5)
    else:
        sm = bgr
        for _ in range(3):
            sm = cv2.bilateralFilter(sm, 13, 120, 120)
        sm = np.clip(sm.astype(np.float32) + 8.0, 0, 255).astype(np.uint8)
        sm = usm(sm, 0.9)
    out = bgr.astype(np.float32) * (1 - m) + sm.astype(np.float32) * m
    return np.clip(out, 0, 255).astype(np.uint8)


def main() -> int:
    ok, why = gh.autoload("enforce")
    print("[head]", ok, why, flush=True)
    det = sg.FaceDet()

    gens = [r for r in sg.build_rows(0) if r["label"] == "gen"][:N_GEN]
    reals = [r for r in sg.build_rows(0) if r["label"] == "real"]
    reals = reals[:: max(1, len(reals) // N_REAL)][:N_REAL]

    rows = []
    for arm, paths in (("gen", gens), ("real", reals)):
        for j, r in enumerate(paths, 1):
            img = sg.imread(r["path"])
            if img is None:
                continue
            for lv in LEVELS:
                work = beautify(img, lv)
                box = det.detect(work)
                if not box:
                    rows.append({"arm": arm, "file": r["file"], "level": lv,
                                 "score": None, "patch_px": 0})
                    continue
                patch = sg.face_patch(work, max(box, key=lambda b: b[2] * b[3]))
                if patch is None:
                    continue
                o = gh.analyze(sg.jpeg_roundtrip(patch))
                rows.append({"arm": arm, "file": r["file"], "level": lv,
                             "score": o["score"], "state": o["state"],
                             "patch_px": int(min(patch.shape[:2])),
                             "lap": round(sg.lap_var(cv2.cvtColor(sg.to_224(patch),
                                                                  cv2.COLOR_BGR2RGB)), 1)})
            if j % 40 == 0:
                print(f"  {arm} {j}/{len(paths)}", flush=True)

    res = {}
    for arm in ("real", "gen"):
        for lv in LEVELS:
            sc = np.array([r["score"] for r in rows
                           if r["arm"] == arm and r["level"] == lv and r["score"] is not None])
            if not len(sc):
                continue
            res[f"{arm}_{lv}"] = {
                "n": int(len(sc)), "median": round(float(np.median(sc)), 3),
                "max": round(float(sc.max()), 3), "min": round(float(sc.min()), 3),
                "over_thr": int((sc >= 0).sum()),
                "lap_median": round(float(np.median([r["lap"] for r in rows
                                                     if r["arm"] == arm and r["level"] == lv
                                                     and r.get("lap")])), 1),
            }
            r2 = res[f"{arm}_{lv}"]
            print(f"[{arm} {lv}] n={r2['n']} 中位 {r2['median']:+.2f} max {r2['max']:+.2f} "
                  f"min {r2['min']:+.2f} 过阈值 {r2['over_thr']}/{r2['n']} lap {r2['lap_median']}",
                  flush=True)

    with open(OUT / "probe-beauty.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["arm", "file", "level", "score", "state",
                                          "patch_px", "lap"])
        w.writeheader()
        for r in rows:
            w.writerow({k: (round(v, 3) if isinstance(v, float) else v) for k, v in r.items()})
    (OUT / "probe-beauty.json").write_text(json.dumps(res, ensure_ascii=False, indent=1),
                                           encoding="utf-8")
    print("[done]", OUT / "probe-beauty.json", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
