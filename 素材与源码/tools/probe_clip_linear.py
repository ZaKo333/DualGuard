"""CLIP 特征线性探针：检验"信号在 GenD 的 1024 维特征里、只是判定头没训过整脸生成"。

做三件事：
  1. 用线上口径（人脸+22% 补丁 → q90 → 224）把 300 生成 / 300 真人过一遍 gend_feat.onnx，
     取 /head/Div_output_0 的 1024 维 pooled 特征。
  2. 在上面训逻辑回归（标准化 + L2），用三种切分报 AUC：
       all   5 折分层（乐观上界，同人同 prompt 会同时出现在训练和测试里）
       lopo  留一人（真人侧 7 人轮留，训练用其余 6 人 + 全部生成）——新真人是否还能分开
       loprompt 留一组（生成侧 6 组 prompt 轮留，训练用其余 5 组 + 全部真人）——换 prompt 是否还稳
  3. 按 lap_var 分层再报一次，检查差距是不是又来自清晰度。

产物：鉴真基线测试/结果/验收/clip-linear-probe.json / -oof.csv
"""
from __future__ import annotations

import json
import pathlib
import re
import sys

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import score_generated as sg  # noqa: E402

FEAT_MODEL = sg.WS / "_对话与产物" / "模型" / "gend_feat.onnx"
FEAT_CACHE = sg.OUT_DIR / "_probe_feats.npz"
OUT_JSON = sg.OUT_DIR / "clip-linear-probe.json"
OUT_CSV = sg.OUT_DIR / "clip-linear-probe-oof.csv"
FEAT_NAME = "/head/Div_output_0"


def person_of(clip: str) -> str:
    m = re.search(r"p(\d{2})", clip or "")
    return f"p{m.group(1)}" if m else "p??"


def collect(rows: list[dict], det, gsess) -> list[dict]:
    """线上口径取图：人脸框+22% 补丁 → q90 → 224。真人按 manifest 帧号回 L0 原视频重取。

    不直接调 sg.measure_patch：它跑完会把 _rgb 丢掉（省内存），这里要留着算特征。
    """
    import cv2

    caps: dict[str, "cv2.VideoCapture"] = {}
    keep: list[dict] = []
    for r in rows:
        if r["label"] == "real":
            clip = r["clip"]
            if clip not in caps:
                caps[clip] = cv2.VideoCapture(str(sg.L0_DIR / clip))
            cap = caps[clip]
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(r["frame_idx"]))
            ok, frame = cap.read()
            if not ok:
                print(f"  [!] 读不到 {clip}#{r['frame_idx']}")
                continue
            src = frame
        else:
            src = sg.imread(r["path"])
            if src is None:
                continue
        dets = det.detect(src)
        if not dets:
            r["face_px"] = 0.0
            continue
        box = max(dets, key=lambda d: d[2] * d[3])
        patch = sg.face_patch(src, box)
        if patch is None:
            continue
        patch = sg.jpeg_roundtrip(patch)
        r["face_px"] = float(min(patch.shape[:2]))
        rgb = cv2.cvtColor(sg.to_224(patch), cv2.COLOR_BGR2RGB)
        r["lap_var"] = round(sg.lap_var(rgb), 3)
        r["_rgb"] = rgb
        keep.append(r)
    for c in caps.values():
        c.release()

    for i in range(0, len(keep), 8):
        chunk = keep[i : i + 8]
        for r, p in zip(chunk, sg.gend_scores(gsess, [r["_rgb"] for r in chunk])):
            r["p_genD"] = float(p)
        if (i // 8) % 15 == 0:
            print(f"  genD {min(i + 8, len(keep))}/{len(keep)}", flush=True)
    return keep


def feat_batch(fs, rgbs: list[np.ndarray]) -> np.ndarray:
    x = np.stack([((r.astype(np.float32) / 255.0 - sg.MEAN) / sg.STD).transpose(2, 0, 1)
                  for r in rgbs]).astype(np.float32)
    return fs.run([FEAT_NAME], {"pixel_values": x})[0]


def build_feats(live: list[dict], cache: pathlib.Path | None = None):
    """补 1024 维 CLIP 特征。有缓存就直接读（跑一次要 4 分钟，调参时别重复跑）。"""
    import onnxruntime as ort

    if cache is not None and cache.exists():
        z = np.load(cache)
        if len(z["feat"]) == len(live):
            for r, v in zip(live, z["feat"]):
                r["_feat"] = v
            print(f"  特征来自缓存 {cache.name}", flush=True)
            return

    providers = [p for p in ("CUDAExecutionProvider", "CPUExecutionProvider")
                 if p in ort.get_available_providers()]
    fs = ort.InferenceSession(str(FEAT_MODEL), providers=providers)
    print(f"特征模型 provider = {fs.get_providers()[0]}", flush=True)

    for i in range(0, len(live), 8):
        chunk = live[i : i + 8]
        out = feat_batch(fs, [r["_rgb"] for r in chunk])
        for r, v in zip(chunk, out):
            r["_feat"] = v.astype(np.float32)
        if (i // 8) % 15 == 0:
            print(f"  feat {min(i + 8, len(live))}/{len(live)}", flush=True)

    if cache is not None:
        np.savez_compressed(cache, feat=np.stack([r["_feat"] for r in live]),
                            names=np.array([r["file"] for r in live]))
        print(f"  特征缓存 -> {cache.name}", flush=True)


def fit_full(x, y, c: float = 1.0):
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    clf = make_pipeline(StandardScaler(),
                        LogisticRegression(C=c, max_iter=3000, class_weight="balanced"))
    clf.fit(x, y)
    return clf


def fit_predict(x_tr, y_tr, x_te, c: float = 1.0) -> np.ndarray:
    return fit_full(x_tr, y_tr, c).decision_function(x_te)


def main() -> int:
    from client.facedet import FaceDet

    cache_p = sg.OUT_DIR / "_probe_patches.npz.npy"   # 546 张 224 补丁 + 标签，省掉重复读视频
    rows = sg.build_rows(0)

    if cache_p.exists():
        z = np.load(cache_p, allow_pickle=True).item()
        live = z["rows"]
        print(f"补丁来自缓存 {cache_p.name}：{len(live)} 张", flush=True)
    else:
        sess, _ = sg.load_gend()
        live = collect(rows, FaceDet(), sess)
        np.save(cache_p, {"rows": live}, allow_pickle=True)
        print(f"补丁缓存 -> {cache_p.name}", flush=True)
    print(f"可用样本 {len(live)}（gen {sum(r['label']=='gen' for r in live)} / "
          f"real {sum(r['label']=='real' for r in live)}）", flush=True)

    build_feats(live, FEAT_CACHE)

    # build_rows 没带 prompt_id，从生成 manifest 补（分组切分要用）
    gen_meta = sg.read_manifest(sg.GEN / "gen_manifest.csv")
    for r in live:
        if r["label"] == "gen" and not r.get("prompt_id"):
            r["prompt_id"] = gen_meta.get(r["file"], {}).get("prompt_id", "?")

    X = np.stack([r["_feat"] for r in live])
    y = np.array([1 if r["label"] == "gen" else 0 for r in live])
    lap = np.array([r["lap_var"] for r in live], dtype=float)
    grp_person = np.array([person_of(r.get("clip", "")) if r["label"] == "real" else "GEN"
                           for r in live])
    grp_prompt = np.array([r.get("prompt_id", "?") if r["label"] == "gen" else "REAL"
                           for r in live])

    print(f"特征 {X.shape}，lap_var 中位 real={np.median(lap[y==0]):.1f} gen={np.median(lap[y==1]):.1f}",
          flush=True)

    res: dict = {"n": {"all": int(len(y)), "gen": int(y.sum()), "real": int((1 - y).sum())},
                 "feat_dim": int(X.shape[1]), "cv": {}}

    # ---- all：5 折分层（乐观上界）
    from sklearn.model_selection import StratifiedKFold
    oof = np.zeros(len(y))
    for tr, te in StratifiedKFold(5, shuffle=True, random_state=0).split(X, y):
        oof[te] = fit_predict(X[tr], y[tr], X[te])
    auc_all = sg.auc(oof[y == 0], oof[y == 1])
    res["cv"]["all_5fold"] = {"auc": round(auc_all, 4),
                              "tpr@1%": round(sg.tpr_at_fpr(oof[y == 0], oof[y == 1]), 4)}
    print(f"[all 5折]     AUC {auc_all:.4f}", flush=True)

    # ---- lopo：留一人（新真人）；测试集 = 该人的真人 + 全部生成
    persons = sorted({g for g in grp_person if g != "GEN"})
    prompts = sorted({g for g in grp_prompt if g != "REAL"})

    def ev(train_mask: np.ndarray, test_mask: np.ndarray) -> float:
        clf = fit_full(X[train_mask], y[train_mask])
        s = clf.decision_function(X[test_mask])
        yt = y[test_mask]
        if yt.min() == yt.max():
            return float("nan")
        return float(sg.auc(s[yt == 0], s[yt == 1]))

    folds = []
    for p in persons:
        tr = grp_person != p                    # 其他 6 人 + 全部生成（有正有负）
        te = (grp_person == p) | (y == 1)       # 该人 + 全部生成
        a = ev(tr, te)
        folds.append({"hold": p, "auc": round(a, 4)})
        print(f"[lopo {p}]      AUC {a:.4f}", flush=True)
    res["cv"]["lopo_person"] = {
        "folds": folds,
        "auc_median": round(float(np.median([f["auc"] for f in folds])), 4),
        "auc_min": round(float(min(f["auc"] for f in folds)), 4),
        "auc_max": round(float(max(f["auc"] for f in folds)), 4)}

    # ---- loprompt：留一组 prompt（新描述）；测试集 = 该组生成 + 全部真人
    folds = []
    for g in prompts:
        tr = grp_prompt != g                    # 全部真人 + 其他 5 组生成
        te = (grp_prompt == g) | (y == 0)       # 该组 + 全部真人
        a = ev(tr, te)
        folds.append({"hold": g, "auc": round(a, 4)})
        print(f"[loprompt {g}]  AUC {a:.4f}", flush=True)
    res["cv"]["loprompt_gen"] = {
        "folds": folds,
        "auc_median": round(float(np.median([f["auc"] for f in folds])), 4),
        "auc_min": round(float(min(f["auc"] for f in folds)), 4),
        "auc_max": round(float(max(f["auc"] for f in folds)), 4)}

    # ---- dual_holdout：同时留一人 + 留一组（最严）；测试集 = 该人真人 + 该组生成
    folds = []
    for p in persons:
        for g in prompts:
            te = (grp_person == p) | (grp_prompt == g)
            a = ev(~te, te)
            folds.append({"hold": f"{p}+{g}", "auc": round(a, 4)})
    res["cv"]["dual_holdout"] = {
        "n_folds": len(folds),
        "auc_median": round(float(np.median([f["auc"] for f in folds])), 4),
        "auc_min": round(float(min(f["auc"] for f in folds)), 4),
        "auc_max": round(float(max(f["auc"] for f in folds)), 4),
        "folds": folds}
    print(f"[dual 留人+留组] AUC 中位 {res['cv']['dual_holdout']['auc_median']:.4f}  "
          f"({len(folds)} 折)", flush=True)

    # ---- 清晰度分层（用 all 折的 oof 分数）
    sa = sg.stratified_auc(oof[y == 0], oof[y == 1], lap, y == 0)
    res["stratified_auc_by_lapvar"] = round(float(sa), 4)
    res["genD_baseline_auc"] = round(sg.auc(
        np.array([r["p_genD"] for r in live if r["label"] == "real"]),
        np.array([r["p_genD"] for r in live if r["label"] == "gen"])), 4)
    res["score_ranges"] = {
        "real_p50": round(float(np.median(oof[y == 0])), 4),
        "gen_p50": round(float(np.median(oof[y == 1])), 4),
    }

    # ---- 反捷径检验：把生成图糊到真人清晰度水平，探针还分不分得开
    # 之前 GenD 的"信号"全来自清晰度（等清晰度下 gen≈real），这里必须同样验一次。
    import cv2
    import onnxruntime as ort

    providers = [p for p in ("CUDAExecutionProvider", "CPUExecutionProvider")
                 if p in ort.get_available_providers()]
    fs = ort.InferenceSession(str(FEAT_MODEL), providers=providers)
    tar = float(np.median(lap[y == 0]))
    gen_rows = [r for r in live if r["label"] == "gen"]
    blurred, sigmas = [], []
    for r in gen_rows:
        img = r["_rgb"]
        lo, hi = 0.0, 10.0
        for _ in range(8):
            mid = (lo + hi) / 2
            b = cv2.GaussianBlur(img, (0, 0), mid)
            if sg.lap_var(b) > tar:
                lo = mid
            else:
                hi = mid
        sig = (lo + hi) / 2
        blurred.append(cv2.GaussianBlur(img, (0, 0), sig))
        sigmas.append(sig)
    bf = []
    for i in range(0, len(blurred), 8):
        bf.append(feat_batch(fs, blurred[i : i + 8]))
    BF = np.vstack(bf)

    clf_all = fit_full(X, y)
    s_real_all = clf_all.decision_function(X[y == 0])
    s_bf = clf_all.decision_function(BF)
    res["blur_control"] = {
        "target_lap_var": round(tar, 1),
        "sigma_p50": round(float(np.median(sigmas)), 3),
        "gen_lap_after": round(float(np.median([sg.lap_var(b) for b in blurred])), 1),
        "auc_after_blur": round(float(sg.auc(s_real_all, s_bf)), 4),
        "gen_score_p50_before": round(float(np.median(clf_all.decision_function(X[y == 1]))), 3),
        "gen_score_p50_after": round(float(np.median(s_bf)), 3),
        "real_score_p50": round(float(np.median(s_real_all)), 3),
    }

    OUT_JSON.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")

    import csv
    with open(OUT_CSV, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["file", "label", "clip", "prompt_id", "face_px", "lap_var", "p_genD", "oof_probe"])
        for r, s in zip(live, oof):
            w.writerow([r["file"], r["label"], r.get("clip", ""), r.get("prompt_id", ""),
                        r.get("face_px", ""), r.get("lap_var", ""), r.get("p_genD", ""),
                        round(float(s), 4)])

    print("\n=== 汇总 ===")
    print(f"GenD 头（基线）      AUC {res['genD_baseline_auc']:.4f}")
    print(f"CLIP 特征 + 线性探针 5 折 AUC {auc_all:.4f}")
    for k in ("lopo_person", "loprompt_gen", "dual_holdout"):
        v = res["cv"][k]
        print(f"{k:14s} 中位 {v['auc_median']:.4f}  区间 {v['auc_min']:.4f}–{v['auc_max']:.4f}")
    print(f"按 lap_var 分层       {res['stratified_auc_by_lapvar']}")
    bc = res["blur_control"]
    print(f"糊到真人清晰度后      AUC {bc['auc_after_blur']:.4f}  "
          f"(lap {bc['target_lap_var']:.0f}, σ{bc['sigma_p50']:.2f}, gen 分数 "
          f"{bc['gen_score_p50_before']:.2f}->{bc['gen_score_p50_after']:.2f}, "
          f"real {bc['real_score_p50']:.2f})")
    print(f"-> {OUT_JSON.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
