"""FairFace 分人种量 FPR（2 号 16:05 要的"亚裔子集 vs 全集差异"）。

为什么换成 FairFace：LFW 600 身份虽然把"7 人小样本"证伪了，但它以西方野外抓拍为主，
而产品受众是中国人。FairFace 带 `race` 标签，能直接量"同一个头在不同人种脸上的分数分布"，
这才是"亚裔 FPR"这个问题的正面回答。

FairFace 的 race 编码（官方）：
    0 White / 1 Black / 2 Latino_Hispanic / 3 East Asian
    4 Southeast Asian / 5 Indian / 6 Middle Eastern

做法与 `probe_lfw_pool.py` 完全一致的口径：YuNet 最大框 → 人脸+22% 边距 → JPEG q90 → 224。
输出：`鉴真基线测试\结果\验收\probe-fairface-race.json`，逐人种 p50/p95/FPR@两档阈值。
"""
from __future__ import annotations

import glob
import json

import cv2
import numpy as np

import probe_lfw_pool as plp
import score_generated as sg

RACE = {0: "White", 1: "Black", 2: "Latino", 3: "EastAsian",
        4: "SoutheastAsian", 5: "Indian", 6: "MiddleEastern"}
PER_RACE = 150
FF_DIR = sg.WS / "_对话与产物" / "语料" / "fairface"
GALLERY = FF_DIR / "faces224"
HEADS = sg.OUT_DIR / "face_gen_head.npz"


def head_scores(x: np.ndarray) -> np.ndarray:
    z = np.load(HEADS, allow_pickle=True)
    mean, scale = z["mean"].astype(np.float32), z["scale"].astype(np.float32)
    w, b = z["w"].astype(np.float32), float(z["b"])
    return ((x - mean) / scale) @ w + b


def collect(n_per: int = PER_RACE) -> list[dict]:
    GALLERY.mkdir(parents=True, exist_ok=True)
    cache = GALLERY / "index.json"
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8"))

    import pyarrow.parquet as pq
    from client.facedet import FaceDet

    det = FaceDet()
    files = sorted(glob.glob(str(FF_DIR / "**" / "*.parquet"), recursive=True))
    rows: list[dict] = []
    cnt = {r: 0 for r in RACE}
    for path in files:
        pf = pq.ParquetFile(path)
        for batch in pf.iter_batches(batch_size=256, columns=["image", "race"]):
            imgs = batch.column("image").to_pylist()
            races = batch.column("race").to_pylist()
            for rec, race in zip(imgs, races):
                race = int(race)
                if cnt.get(race, n_per) >= n_per:
                    continue
                src = cv2.imdecode(np.frombuffer(rec["bytes"], dtype=np.uint8), cv2.IMREAD_COLOR)
                if src is None:
                    continue
                dets = det.detect(src)
                if not dets:
                    continue
                box = max(dets, key=lambda d: d[2] * d[3])
                patch = sg.face_patch(src, box)
                if patch is None:
                    continue
                rgb = cv2.cvtColor(sg.to_224(sg.jpeg_roundtrip(patch)), cv2.COLOR_BGR2RGB)
                name = f"r{race}_{cnt[race]:04d}.jpg"
                ok, enc = cv2.imencode(".jpg", cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR),
                                       [cv2.IMWRITE_JPEG_QUALITY, 92])
                if ok:
                    (GALLERY / name).write_bytes(enc.tobytes())
                rows.append({"file": name, "race": race, "race_name": RACE[race],
                             "face_px": float(min(patch.shape[:2])),
                             "lap_var": round(sg.lap_var(rgb), 3)})
                cnt[race] += 1
            if all(cnt.get(r, 0) >= n_per for r in RACE):
                break
        if all(cnt.get(r, 0) >= n_per for r in RACE):
            break
    cache.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    print("采集完成：", {RACE[r]: c for r, c in cnt.items()}, flush=True)
    return rows


def main() -> int:
    import onnxruntime as ort

    rows = collect()
    providers = [p for p in ("CUDAExecutionProvider", "CPUExecutionProvider")
                 if p in ort.get_available_providers()]
    fs = ort.InferenceSession(str(plp.FEAT_MODEL), providers=providers)
    z = np.load(HEADS, allow_pickle=True)
    thr_gen_p01 = float(z["thr"])
    thr_lfw_p99 = 7.395

    for i in range(0, len(rows), 8):
        chunk = rows[i : i + 8]
        rgbs = []
        for r in chunk:
            arr = cv2.imdecode(np.frombuffer((GALLERY / r["file"]).read_bytes(), np.uint8),
                               cv2.IMREAD_COLOR)
            rgbs.append(cv2.cvtColor(arr, cv2.COLOR_BGR2RGB))
        for r, s in zip(chunk, head_scores(plp.feat_batch(fs, rgbs))):
            r["score"] = float(s)
        if (i // 8) % 20 == 0:
            print(f"  score {min(i + 8, len(rows))}/{len(rows)}", flush=True)

    out = {"thresholds": {"gen_p01": round(thr_gen_p01, 3), "lfw_p99": thr_lfw_p99},
           "per_race": {}, "n_per_race": {}}
    allsc = []
    for race, name in RACE.items():
        s = np.array([r["score"] for r in rows if r["race"] == race])
        if not len(s):
            continue
        allsc.append(s)
        out["per_race"][name] = {
            "n": int(len(s)),
            "p50": round(float(np.median(s)), 3),
            "p95": round(float(np.quantile(s, 0.95)), 3),
            "max": round(float(s.max()), 3),
            "fpr@gen_p01": round(float(np.mean(s >= thr_gen_p01)), 4),
            "fpr@lfw_p99": round(float(np.mean(s >= thr_lfw_p99)), 4),
            "lap_var_p50": round(float(np.median([r["lap_var"] for r in rows if r["race"] == race])), 1)}
    s_all = np.concatenate(allsc)
    out["all_races"] = {"n": int(len(s_all)), "p50": round(float(np.median(s_all)), 3),
                        "fpr@gen_p01": round(float(np.mean(s_all >= thr_gen_p01)), 4),
                        "fpr@lfw_p99": round(float(np.mean(s_all >= thr_lfw_p99)), 4)}
    ea = np.array([r["score"] for r in rows if r["race"] == 3])
    out["east_asian_vs_all_delta"] = {
        "p50_delta": round(float(np.median(ea) - np.median(s_all)), 3),
        "fpr_delta_at_lfw_p99": round(float(np.mean(ea >= thr_lfw_p99)
                                            - np.mean(s_all >= thr_lfw_p99)), 4)}

    (sg.OUT_DIR / "probe-fairface-race.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    for name, v in out["per_race"].items():
        print(f"{name:15s} n={v['n']:3d} p50 {v['p50']:+7.3f} p95 {v['p95']:+7.3f} "
              f"FPR@6.62 {v['fpr@gen_p01']:6.2%} FPR@7.40 {v['fpr@lfw_p99']:6.2%} "
              f"lap {v['lap_var_p50']:.0f}", flush=True)
    print("all:", out["all_races"], flush=True)
    print("EastAsian vs all:", out["east_asian_vs_all_delta"], flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
