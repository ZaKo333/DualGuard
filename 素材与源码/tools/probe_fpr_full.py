"""大样本误报面：用公开真人集把"阈值 0.0 到底安不安全"量出来。

现在手上只有两侧：我们自己 7 个人 210 条真机帧（max −5.01）+ 1350 张公开池抽样。
这个脚本把公开池拉到上万张，给出：
    · 分数分位数（p50/p90/p99/p99.9/max）—— 判断裕度
    · 各阈值下的 FPR（−5 … +2）—— 画裕度曲线
    · 分人种 / 分性别（FairFace）—— 谁最容易误报
    · 检出率（检不到脸的比例）—— 影响覆盖率口径

用法：
    python probe_fpr_full.py --lfw 8000 --fair 8000
输出：
    鉴真基线测试\\结果\\验收\\fpr-full-scores.csv
    鉴真基线测试\\结果\\验收\\fpr-full.json
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

import cv2
import numpy as np
import pyarrow.parquet as pq

sys.path.insert(0, str(Path(__file__).resolve().parent))
import score_generated as sg  # noqa: E402

sys.path.insert(0, str(sg.WS / "素材与源码/server/core/face"))
import generated_head as gh  # noqa: E402

CORPUS = sg.WS / "_对话与产物" / "语料"
LFW_PQ = CORPUS / "lfw" / "data" / "train-00000-of-00001.parquet"
FAIR_PQ = CORPUS / "fairface" / "1.25" / "train-00000-of-00004-e715178553977907.parquet"
RACE = {0: "White", 1: "Black", 2: "Latino", 3: "EastAsian",
        4: "SoutheastAsian", 5: "Indian", 6: "MiddleEastern"}
THRS = (-5, -3, -2, -1, 0, 1, 2)


def decode(raw: bytes) -> np.ndarray | None:
    if not raw:
        return None
    return cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)


def score_img(img: np.ndarray, det) -> tuple[float | None, int]:
    box = det.detect(img)
    if not box:
        return None, 0
    patch = sg.face_patch(img, max(box, key=lambda b: b[2] * b[3]))
    if patch is None:
        return None, 0
    o = gh.analyze(sg.jpeg_roundtrip(patch))
    return o["score"], int(min(patch.shape[:2]))


def walk_lfw(limit: int, det):
    rows = []
    pf = pq.ParquetFile(LFW_PQ)
    for batch in pf.iter_batches(batch_size=256, columns=["image", "filename"]):
        imgs = batch.column("image").to_pylist()
        names = batch.column("filename").to_pylist()
        for meta, name in zip(imgs, names):
            img = decode((meta or {}).get("bytes") if isinstance(meta, dict) else None)
            if img is None:
                continue
            sc, px = score_img(img, det)
            rows.append({"source": "lfw", "file": name, "score": sc, "patch_px": px,
                         "group": ""})
            if len(rows) % 500 == 0:
                print(f"  lfw {len(rows)}", flush=True)
            if len(rows) >= limit:
                return rows
    return rows


def walk_fair(limit: int, det):
    """按人种均衡抽样：每个 race 取 limit/7 张。"""
    per = max(1, limit // len(RACE))
    count = {k: 0 for k in RACE}
    rows = []
    pf = pq.ParquetFile(FAIR_PQ)
    for batch in pf.iter_batches(batch_size=256, columns=["image", "race", "gender", "age"]):
        imgs = batch.column("image").to_pylist()
        races = batch.column("race").to_pylist()
        genders = batch.column("gender").to_pylist()
        ages = batch.column("age").to_pylist()
        for meta, race, gender, age in zip(imgs, races, genders, ages):
            if count.get(race, 0) >= per:
                continue
            img = decode(meta.get("bytes") if isinstance(meta, dict) else None)
            if img is None:
                continue
            sc, px = score_img(img, det)
            group = f"{RACE.get(race, race)}/{gender}/{age}"
            rows.append({"source": "fairface", "file": group, "score": sc,
                         "patch_px": px, "group": group})
            count[race] = count.get(race, 0) + 1
            if sum(count.values()) % 500 == 0:
                print(f"  fairface {sum(count.values())}", flush=True)
            if all(v >= per for v in count.values()):
                return rows
    return rows


def summarise(rows: list[dict], tag: str) -> dict:
    sc = np.array([r["score"] for r in rows if r["score"] is not None], dtype=float)
    no_face = sum(1 for r in rows if r["score"] is None)
    if not len(sc):
        return {"tag": tag, "n": len(rows), "no_face": no_face, "scored": 0}
    out = {
        "tag": tag, "n": len(rows), "scored": int(len(sc)), "no_face": no_face,
        "no_face_rate": round(no_face / max(1, len(rows)), 4),
        "p50": round(float(np.percentile(sc, 50)), 2),
        "p90": round(float(np.percentile(sc, 90)), 2),
        "p99": round(float(np.percentile(sc, 99)), 2),
        "p99_9": round(float(np.percentile(sc, 99.9)), 2),
        "max": round(float(sc.max()), 2),
        "margin_to_thr": round(float(-sc.max()), 2),      # 正数=离阈值还有多少分
    }
    for t in THRS:
        out[f"fpr@{t}"] = round(float((sc >= t).mean()) * 100, 3)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lfw", type=int, default=8000)
    ap.add_argument("--fair", type=int, default=8000)
    a = ap.parse_args()

    ok, why = gh.autoload("enforce")
    print("[head]", ok, why, flush=True)
    det = sg.FaceDet()

    rows: list[dict] = []
    if a.lfw:
        print(f"[lfw] 目标 {a.lfw}", flush=True)
        rows += walk_lfw(a.lfw, det)
    if a.fair:
        print(f"[fairface] 目标 {a.fair}", flush=True)
        rows += walk_fair(a.fair, det)

    with open(sg.OUT_DIR / "fpr-full-scores.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["source", "file", "score", "patch_px", "group"])
        w.writeheader()
        for r in rows:
            w.writerow({k: (round(v, 3) if isinstance(v, float) else v) for k, v in r.items()})

    res = {"all": summarise(rows, "all")}
    for src in ("lfw", "fairface"):
        sub = [r for r in rows if r["source"] == src]
        if sub:
            res[src] = summarise(sub, src)
    # 分人种（只 FairFace 有 group）
    races = sorted({r["group"].split("/")[0] for r in rows if r["group"]})
    res["by_race"] = {}
    for rc in races:
        sub = [r for r in rows if r["group"].startswith(rc + "/")]
        if sub:
            res["by_race"][rc] = summarise(sub, rc)

    (sg.OUT_DIR / "fpr-full.json").write_text(json.dumps(res, ensure_ascii=False, indent=1),
                                              encoding="utf-8")
    for k in ("all", "lfw", "fairface"):
        if k in res:
            r = res[k]
            print(f"[{k}] n={r['n']} 有分 {r['scored']} 无脸 {r['no_face']} "
                  f"p50 {r['p50']} p99 {r['p99']} p99.9 {r['p99_9']} max {r['max']} "
                  f"裕度 {r['margin_to_thr']} FPR@0 {r['fpr@0']}%", flush=True)
    for rc, r in res["by_race"].items():
        print(f"  {rc:16s} n={r['n']:5d} p50 {r['p50']:6.2f} max {r['max']:6.2f} "
              f"FPR@0 {r['fpr@0']:.2f}%", flush=True)
    print("[done]", sg.OUT_DIR / "fpr-full.json", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
