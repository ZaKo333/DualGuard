"""把"真人"这一侧的分布补全：用公开真人脸当负样本，重训判定头，看能不能救回通用性。

现状（`probe_fpr_full.py` + `probe_operating_curve.py` 的结果）：
    · 我们的真机帧 300 张：中位 −7.16、最大 +0.46
    · 公开真人脸 9131 张（FairFace 7987 + LFW 1144）：中位 +3.4、最大 +9.35
    · 生成 296 张：全部 +6.0 以上
也就是说现在的头学到的"真人"= **只有我们这 7 个人 + 这一条摄像头链路**，
任何"别处的真人照片"都会被推到阈值上方（阈值 0 时公开池误报 92%）。

这个脚本做原型验证：把公开真人脸加进负样本重训，然后三边同时测
    · 公开池（留出，不参与训练）FPR
    · 我们自己 300 帧 FPR（另跑留一人）
    · 生成 296 张 TPR
只产出候选权重 `face_gen_head_v2.npz`，**不覆盖线上 `face_gen_head.npz`**。

产物：鉴真基线测试\\结果\\验收\\fit-head-v2.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import cv2
import numpy as np
import pyarrow.parquet as pq
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler

sys.path.insert(0, str(Path(__file__).resolve().parent))
import score_generated as sg  # noqa: E402
import multiscale_face as mf  # noqa: E402

sys.path.insert(0, str(sg.WS / "素材与源码/server/core/face"))
import generated_scorer as gs  # noqa: E402

FAIR = sg.WS / "_对话与产物/语料/fairface/1.25/train-00000-of-00004-e715178553977907.parquet"
LFW = sg.WS / "_对话与产物/语料/lfw/data/train-00000-of-00001.parquet"
CACHE = sg.OUT_DIR / "_head_v2_feats.npz"

N_TRAIN, N_TEST = 3000, 2000
LFW_MAX = 4000


def iter_parquet(path: Path, start: int, stop: int):
    """流式读 parquet [start, stop) 行，返回 (key, bgr)。"""
    pf = pq.ParquetFile(path)
    seen = 0
    for batch in pf.iter_batches(batch_size=256, columns=["image"]):
        for row in batch.column(0):
            if seen >= stop:
                return
            i = seen
            seen += 1
            if i < start:
                continue
            raw = row["bytes"].as_py()
            img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
            if img is None:
                continue
            if img.ndim == 2:
                img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
            yield f"{i}", img


def feats_batch(sess, input_name: str, patches) -> list[np.ndarray]:
    arr = np.concatenate([gs.preprocess(p) for p in patches], axis=0)
    return list(sess.run([gs.FEAT_NAME], {input_name: arr})[0])


def main() -> int:
    det = sg.FaceDet()
    sc = gs.build()
    sess, input_name = sc.sess, sc.input_name

    feats: dict[str, np.ndarray] = {}
    meta: dict[str, int] = {}
    if CACHE.exists():
        z = np.load(CACHE, allow_pickle=True)
        feats = {k: z[k] for k in z.files if k not in ("meta", "_meta")}
        if "_meta" in z.files:
            meta = json.loads(str(z["_meta"]))
        print(f"[cache] {len(feats)} 条", flush=True)

    def add(key: str, img: np.ndarray) -> bool:
        if key in feats:
            return True
        box, _ = mf.find_face(img, det)
        if box is None:
            return False
        patch = sg.face_patch(img, box)
        if patch is None or min(patch.shape[:2]) < 160:
            return False
        feats[key] = feats_batch(sess, input_name, [sg.jpeg_roundtrip(patch)])[0]
        meta[key] = int(min(patch.shape[:2]))
        return True

    # 1. 公开池
    for tag, path, a, b in (("fair_train", FAIR, 0, N_TRAIN),
                            ("fair_test", FAIR, N_TRAIN, N_TRAIN + N_TEST),
                            ("lfw_test", LFW, 0, LFW_MAX)):
        if not path.exists():
            print(f"[skip] {path}", flush=True)
            continue
        n0, rows = len(feats), 0
        for i, (key, img) in enumerate(iter_parquet(path, a, b)):
            rows += 1
            add(f"{tag}:{key}", img)
            if rows % 500 == 0:
                print(f"  {tag} {rows}（累计新增 {len(feats) - n0}）", flush=True)
        print(f"[{tag}] 处理 {rows} 行，新增 {len(feats) - n0}", flush=True)
        np.savez_compressed(CACHE, **feats, _meta=np.array(json.dumps(meta)))

    # 2. 我们自己的两批（生成走多尺度找脸，覆盖率更高）
    for r in sg.build_rows(0):
        img = sg.imread(r["path"])
        if img is None:
            continue
        add(f"{'gen' if r['label'] == 'gen' else 'ours'}:{r['file']}", img)
    np.savez_compressed(CACHE, **feats, _meta=np.array(json.dumps(meta)))
    print(f"[save] {CACHE} 共 {len(feats)}", flush=True)

    # 3. 组表
    keys = list(feats)
    X = np.stack([feats[k] for k in keys]).astype(np.float32)
    grp = np.array([k.split(":")[0] for k in keys])
    y = np.array([0 if g in ("fair_train", "fair_test", "lfw_test", "ours") else 1 for g in grp])

    tr = np.isin(grp, ["fair_train", "gen", "ours"])
    scaler = StandardScaler().fit(X[tr])
    lr = LogisticRegression(C=1.0, max_iter=3000, class_weight="balanced")
    lr.fit(scaler.transform(X[tr]), y[tr])

    Z = scaler.transform(X)
    new = Z @ lr.coef_[0] + lr.intercept_[0]
    head = np.load(gs.HEAD_NPZ, allow_pickle=True)
    old = ((X - head["mean"]) / head["scale"]) @ head["w"] + float(head["b"])

    res = {"n": {g: int((grp == g).sum()) for g in np.unique(grp)}, "curve": []}
    m_gen, m_ours = grp == "gen", grp == "ours"
    print("\n thr   新TPR 新FPR公开 新FPR_LFW 新FPR我们 ‖ 旧TPR 旧FPR公开", flush=True)
    for t in (-2.0, 0.0, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0):
        row = {"thr": t,
               "tpr_gen": round(float((new[m_gen] >= t).mean()) * 100, 2),
               "fpr_fair": round(float((new[grp == "fair_test"] >= t).mean()) * 100, 3),
               "fpr_lfw": round(float((new[grp == "lfw_test"] >= t).mean()) * 100, 3),
               "fpr_ours": round(float((new[m_ours] >= t).mean()) * 100, 3),
               "old_tpr_gen": round(float((old[m_gen] >= t).mean()) * 100, 2),
               "old_fpr_fair": round(float((old[grp == "fair_test"] >= t).mean()) * 100, 3),
               "old_fpr_ours": round(float((old[m_ours] >= t).mean()) * 100, 3)}
        res["curve"].append(row)
        print(f"{t:+5.1f}  {row['tpr_gen']:6.2f} {row['fpr_fair']:9.3f} {row['fpr_lfw']:9.3f} "
              f"{row['fpr_ours']:8.3f} ‖ {row['old_tpr_gen']:6.2f} {row['old_fpr_fair']:9.3f}",
              flush=True)

    # 4. 留一人（我们自己的 7 人）看新头会不会过拟合这 7 张脸
    ours_keys = [k for k in keys if k.startswith("ours:")]
    lopo = []
    for p in sorted({k.split(":")[1][:3] for k in ours_keys}):
        te = np.array([k in ours_keys and k.split(":")[1].startswith(p) for k in keys])
        trm = tr & ~te
        sc2 = StandardScaler().fit(X[trm])
        lr2 = LogisticRegression(C=1.0, max_iter=3000, class_weight="balanced")
        lr2.fit(sc2.transform(X[trm]), y[trm])
        s2 = sc2.transform(X[te]) @ lr2.coef_[0] + lr2.intercept_[0]
        lopo.append({"person": p, "n": int(te.sum()),
                     "fpr@0": round(float((s2 >= 0).mean()) * 100, 2),
                     "fpr@4": round(float((s2 >= 4).mean()) * 100, 2),
                     "fpr@6": round(float((s2 >= 6).mean()) * 100, 2)})
    res["lopo_ours"] = lopo
    print("\n留一人（新头）：", json.dumps(lopo, ensure_ascii=False), flush=True)

    np.savez_compressed(sg.OUT_DIR / "face_gen_head_v2.npz",
                        w=lr.coef_[0].astype(np.float32), b=np.float32(lr.intercept_[0]),
                        mean=scaler.mean_.astype(np.float32), scale=scaler.scale_.astype(np.float32),
                        thr=np.float32(6.0), meta=np.array(json.dumps(res["n"])))
    (sg.OUT_DIR / "fit-head-v2.json").write_text(
        json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print("[done]", sg.OUT_DIR / "fit-head-v2.json", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
