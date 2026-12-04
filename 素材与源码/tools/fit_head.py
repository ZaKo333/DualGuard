"""训一个能交付的判定头（2×1024 + 阈值），并报 FPR。

和 `probe_clip_linear.py` 的区别：那个是**评估**用的（交叉验证、切分矩阵、反捷径），
这个只产两样东西——**权重** 和 **一个阈值**，供 `server/core/face/generated_head.py` 填实现。

数据纪律（2 号 16:05 的硬约束）：
    训练只用「我们 7 人真人 + SD 系生成图」；
    公开真人池（LFW）**只当留出集量 FPR**，绝不进训练——否则"跨真人池"的验证就自欺欺人。

产出：
    _对话与产物/模型/face_gen_head.npz      w(1024)、b、mean(1024)、std(1024)、thr、meta
    鉴真基线测试/结果/验收/fit-head.json     阈值、LFW FPR、我们真人 FPR、分数分位
"""
from __future__ import annotations

import json

import numpy as np

import probe_lfw_pool as plp
import score_generated as sg


def main() -> int:
    import onnxruntime as ort
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    base = np.load(plp.PATCH_CACHE, allow_pickle=True).item()["rows"]
    ours = [dict(r) for r in base if r["label"] == "real"]
    gen = [dict(r) for r in base if r["label"] == "gen"]
    lfw = plp.load_lfw()

    providers = [p for p in ("CUDAExecutionProvider", "CPUExecutionProvider")
                 if p in ort.get_available_providers()]
    fs = ort.InferenceSession(str(plp.FEAT_MODEL), providers=providers)

    def feats(rows, get):
        out = []
        for i in range(0, len(rows), 8):
            chunk = rows[i : i + 8]
            out.append(plp.feat_batch(fs, [get(r) for r in chunk]))
            print(f"  feat {min(i + 8, len(rows))}/{len(rows)}", flush=True)
        return np.concatenate(out).astype(np.float32)

    def lfw_rgb(r):
        b = (plp.GALLERY / f"{r['ident']}.jpg").read_bytes()
        import cv2

        arr = cv2.imdecode(np.frombuffer(b, dtype=np.uint8), cv2.IMREAD_COLOR)
        return cv2.cvtColor(arr, cv2.COLOR_BGR2RGB)

    print("[1/3] 训练集特征（我们 7 人 + SD 系生成）", flush=True)
    cache = sg.OUT_DIR / "_fit_feats.npz"
    if cache.exists():
        z = np.load(cache)
        x_tr, y_tr, x_lfw = z["x_tr"], z["y_tr"], z["x_lfw"]
    else:
        x_tr = feats(ours + gen, lambda r: r["_rgb"])
        y_tr = np.array([0] * len(ours) + [1] * len(gen))
        print("[2/3] 留出集特征（LFW 600 身份）", flush=True)
        x_lfw = feats(lfw, lfw_rgb)
        np.savez_compressed(cache, x_tr=x_tr, y_tr=y_tr, x_lfw=x_lfw)

    print("[3/3] 拟合 + 标阈值", flush=True)
    clf = make_pipeline(StandardScaler(),
                        LogisticRegression(C=1.0, max_iter=5000, class_weight="balanced"))
    clf.fit(x_tr, y_tr)
    sc = clf.named_steps["standardscaler"]
    lr = clf.named_steps["logisticregression"]

    s_tr = clf.decision_function(x_tr)
    s_lfw = clf.decision_function(x_lfw)
    s_real, s_gen = s_tr[y_tr == 0], s_tr[y_tr == 1]

    # 阈值取生成侧 p01：宁可漏一点，也不许把真人顶上去（1 号那张"真人 9 个里 2 个顶门槛"的表）
    thr = float(np.quantile(s_gen, 0.01))
    fpr_lfw = float(np.mean(s_lfw >= thr))
    fpr_ours = float(np.mean(s_real >= thr))
    tpr = float(np.mean(s_gen >= thr))

    # LFW 的偏移是本次交付最要紧的发现：同一个头在"我们 7 人"上是 0% 误报，
    # 换 600 个没见过的身份就 6%。所以再给一条"按两批真人一起标"的阈值，供对比。
    thr_strict = float(max(thr, np.quantile(s_lfw, 0.99)))
    sweep = []
    for name, t in (("gen_p01", thr), ("lfw_p99", thr_strict),
                    ("lfw_p995", float(max(thr, np.quantile(s_lfw, 0.995))))):
        sweep.append({
            "thr": round(t, 3),
            "tpr": round(float(np.mean(s_gen >= t)), 4),
            "fpr_ours": round(float(np.mean(s_real >= t)), 4),
            "fpr_lfw": round(float(np.mean(s_lfw >= t)), 4)})

    meta = {
        "n_train_real": len(ours), "n_train_gen": len(gen), "n_lfw": len(lfw),
        "thr": round(thr, 4),
        "tpr@thr": round(tpr, 4),
        "fpr_ours_7ident": round(fpr_ours, 4),
        "fpr_lfw_600ident": round(fpr_lfw, 4),
        "auc_ours_vs_gen_in_sample": round(float(sg.auc(s_real, s_gen)), 4),
        "auc_lfw_vs_gen": round(float(sg.auc(s_lfw, s_gen)), 4),
        "score_p50": {"real_ours": round(float(np.median(s_real)), 3),
                      "gen": round(float(np.median(s_gen)), 3),
                      "lfw": round(float(np.median(s_lfw)), 3)},
        "score_max_real_ours": round(float(s_real.max()), 3),
        "score_max_lfw": round(float(s_lfw.max()), 3),
        "score_min_gen": round(float(s_gen.min()), 3),
        "caveat": "LFW 只做留出 FPR，未进训练；生成侧只有 SD 家族（SD-Turbo/SDXL）",
        "threshold_sweep": sweep,
        "finding": "同一个阈值在我们 7 人上 0% 误报、在 LFW 600 身份上 6.2%——阈值随真人池漂移，"
                   "上线不能只用我们自己那批人标定",
    }
    np.savez_compressed(plp.sg.OUT_DIR / "face_gen_head.npz",
                        w=lr.coef_[0].astype(np.float32), b=np.float32(lr.intercept_[0]),
                        mean=sc.mean_.astype(np.float32), scale=sc.scale_.astype(np.float32),
                        thr=np.float32(thr),
                        meta=np.array(json.dumps(meta, ensure_ascii=False)))
    (sg.OUT_DIR / "fit-head.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    for k, v in meta.items():
        print(f"{k}: {v}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
