"""把"阈值 0.0"变成一条可交代的工作特性曲线。

输入两侧：
    · 真人：`fpr-full-scores.csv`（LFW + FairFace 大样本，由 probe_fpr_full.py 产出）
            + 我们自己 7 人 300 帧（现场链路口径）
    · 生成：`gen300` 300 张（多尺度找脸 + 判定头打分，尽量把 54 张检不到脸的补回来）

输出每 0.5 分一档的 TPR / FPR / 净收益，以及三条候选工作点的量化代价：
    · 0.0  当前部署点
    · −2.0 稳健点（给美颜/小脸留余量）
    · +2.0 保守点（只报很确定的）

产物：鉴真基线测试\\结果\\验收\\operating-curve.json + .csv
"""
from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import score_generated as sg  # noqa: E402
import multiscale_face as mf  # noqa: E402

sys.path.insert(0, str(sg.WS / "素材与源码/server/core/face"))
import generated_head as gh  # noqa: E402

GRID = np.arange(-9.0, 9.01, 0.5)


def gen_scores(det) -> dict:
    """300 张生成图 → 分数（多尺度找脸）。顺带把覆盖率记下来。"""
    out, miss = [], 0
    for r in sg.build_rows(0):
        if r["label"] != "gen":
            continue
        img = sg.imread(r["path"])
        if img is None:
            miss += 1
            continue
        box, _ = mf.find_face(img, det)
        if box is None:
            miss += 1
            continue
        patch = sg.face_patch(img, box)
        if patch is None:
            miss += 1
            continue
        out.append((r["file"], gh.analyze(sg.jpeg_roundtrip(patch))["score"]))
    return {"scores": out, "n": len(out), "miss": miss}


def real_scores_ours(det) -> list[float]:
    """我们自己 300 帧，走线上口径。"""
    out = []
    for r in sg.build_rows(0):
        if r["label"] != "real":
            continue
        img = sg.imread(r["path"])
        if img is None:
            continue
        box, _ = mf.find_face(img, det)
        if box is None:
            continue
        patch = sg.face_patch(img, box)
        if patch is not None:
            out.append(gh.analyze(sg.jpeg_roundtrip(patch))["score"])
    return out


def curve(neg: np.ndarray, pos: np.ndarray) -> list[dict]:
    rows = []
    for t in GRID:
        tpr = float((pos >= t).mean()) * 100
        fpr = float((neg >= t).mean()) * 100
        rows.append({"thr": round(float(t), 2), "tpr": round(tpr, 3),
                     "fpr": round(fpr, 4), "youden": round(tpr / 100 - fpr / 100, 4)})
    return rows


def main() -> int:
    ok, why = gh.autoload("enforce")
    print("[head]", ok, why, flush=True)
    det = sg.FaceDet()

    g = gen_scores(det)
    print(f"[gen] 有分 {g['n']}/300 无脸 {g['miss']}", flush=True)
    pos = np.array([s for _, s in g["scores"]])

    ours = np.array(real_scores_ours(det))
    print(f"[real 我们] n={len(ours)} 中位 {np.median(ours):+.2f} max {ours.max():+.2f}",
          flush=True)

    pub = []
    csv_p = sg.OUT_DIR / "fpr-full-scores.csv"
    if csv_p.exists():
        with open(csv_p, encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                if r["score"]:
                    pub.append(float(r["score"]))
        print(f"[real 公开池] n={len(pub)}", flush=True)
    pub = np.array(pub)

    allneg = np.concatenate([ours, pub]) if len(pub) else ours
    res = {
        "n_pos": int(len(pos)), "n_neg_ours": int(len(ours)), "n_neg_public": int(len(pub)),
        "gen_score_range": [round(float(pos.min()), 2), round(float(pos.max()), 2)],
        "ours_range": [round(float(ours.min()), 2), round(float(ours.max()), 2)],
        "public_max": round(float(pub.max()), 2) if len(pub) else None,
        "curve_all_neg": curve(allneg, pos),
        "curve_ours_neg": curve(ours, pos),
    }

    # 三条工作点
    def at(thr: float) -> dict:
        return {"thr": thr,
                "tpr": round(float((pos >= thr).mean()) * 100, 2),
                "fpr_ours": round(float((ours >= thr).mean()) * 100, 3),
                "fpr_public": round(float((pub >= thr).mean()) * 100, 4) if len(pub) else None}
    res["operating_points"] = {name: at(t) for name, t in
                               (("current", 0.0), ("robust", -2.0), ("conservative", 2.0))}

    (sg.OUT_DIR / "operating-curve.json").write_text(
        json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    with open(sg.OUT_DIR / "operating-curve.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["thr", "tpr", "fpr", "youden"])
        w.writeheader()
        w.writerows(curve(allneg, pos))

    print("\n阈值    TPR      FPR(全部真人)    FPR(我们自己)")
    for r in curve(allneg, pos):
        if abs(r["thr"] * 2 - round(r["thr"] * 2)) < 1e-6 and r["thr"] in (-4, -2, -1, 0, 1, 2, 4):
            share_ours = float((ours >= r["thr"]).mean()) * 100
            print(f"{r['thr']:+.1f}   {r['tpr']:6.2f}%  {r['fpr']:10.4f}%     {share_ours:8.3f}%")
    print("\n工作点：", json.dumps(res["operating_points"], ensure_ascii=False), flush=True)
    print("[done]", sg.OUT_DIR / "operating-curve.json", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
