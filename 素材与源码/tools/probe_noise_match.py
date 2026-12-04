"""反捷径 3：噪声/颗粒度对照。

疑点：真人那一臂来自 1022×1286 的 H.264 网络摄像头帧，生成那一臂是干净 PNG 缩下来。
如果生成图"更干净"，探针可能读的是"有没有颗粒"而不是"像不像生成"。

实测（见输出）：**方向是反的**——生成图的高通残差（颗粒）比真人还高（7.48 vs 5.25），
因为 SD 系列会往皮肤上加高频纹理，而网络摄像头帧被降噪和 H.264 抹平了。
所以"生成图更干净"这条捷径不成立。为稳妥起见再做一次反向处理：
把生成图的颗粒压到真人同一水平，看探针是否还分得开。
"""
from __future__ import annotations

import json
import re

import cv2
import numpy as np

import score_generated as sg

PATCH_CACHE = sg.OUT_DIR / "_probe_patches.npz.npy"
FEAT_MODEL = sg.WS / "_对话与产物" / "模型" / "gend_feat.onnx"
FEAT_NAME = "/head/Div_output_0"


def noise_proxy(rgb224: np.ndarray) -> float:
    """脸心 40% 区域的高通残差标准差（皮肤平坦区，避开边缘）。"""
    g = cv2.cvtColor(rgb224, cv2.COLOR_RGB2GRAY).astype(np.float32)
    s = g.shape[0]
    o, m = int(s * 0.30), int(s * 0.40)
    roi = g[o : o + m, o : o + m]
    hp = roi - cv2.GaussianBlur(roi, (0, 0), 1.2)
    return float(hp.std())


def smooth_to(rgb: np.ndarray, target: float) -> tuple[np.ndarray, float, str]:
    """用 medianBlur 逐档压颗粒，直到代理 ≤ target。"""
    cur, how = rgb, "none"
    for k in (3, 5, 7):
        if noise_proxy(cur) <= target:
            break
        cur = cv2.medianBlur(cur, k)
        how = f"median{k}"
    return cur, noise_proxy(cur), how


def feat_batch(fs, rgbs: list[np.ndarray]) -> np.ndarray:
    x = np.stack([((r.astype(np.float32) / 255.0 - sg.MEAN) / sg.STD).transpose(2, 0, 1)
                  for r in rgbs]).astype(np.float32)
    return fs.run([FEAT_NAME], {"pixel_values": x})[0]


def person_of(row: dict) -> str:
    m = re.search(r"p(\d{2})", str(row.get("clip", "")))
    return "p" + m.group(1) if m else "?"


def evaluate(real: list[dict], gen: list[dict], fs) -> dict:
    for i in range(0, len(gen), 8):
        for r, v in zip(gen[i : i + 8], feat_batch(fs, [r["_rgb"] for r in gen[i : i + 8]])):
            r["_feat"] = v.astype(np.float32)
    for i in range(0, len(real), 8):
        for r, v in zip(real[i : i + 8], feat_batch(fs, [r["_rgb"] for r in real[i : i + 8]])):
            r["_feat"] = v.astype(np.float32)

    from sklearn.linear_model import LogisticRegression
    from sklearn.model_selection import StratifiedKFold
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    live = real + gen
    X = np.stack([r["_feat"] for r in live])
    y = np.array([1 if r["label"] == "gen" else 0 for r in live])

    def mk():
        return make_pipeline(StandardScaler(),
                             LogisticRegression(C=1.0, max_iter=3000, class_weight="balanced"))

    oof = np.zeros(len(y))
    for tr, te in StratifiedKFold(5, shuffle=True, random_state=0).split(X, y):
        oof[te] = mk().fit(X[tr], y[tr]).decision_function(X[te])
    auc5 = float(sg.auc(oof[y == 0], oof[y == 1]))
    tpr = float(sg.tpr_at_fpr(oof[y == 0], oof[y == 1]))

    is_gen = y == 1
    persons = sorted({person_of(r) for r in real})
    per_p = np.array([person_of(r) if r["label"] == "real" else "GEN" for r in live])
    aucs = {}
    for p in persons:
        te = (per_p == p) | is_gen
        tr = per_p != p                      # 其他真人的真人 + 全部生成（生成在训练里见过）
        if len(np.unique(y[tr])) < 2:
            continue
        s = mk().fit(X[tr], y[tr]).decision_function(X[te])
        yt = y[te]
        aucs[p] = round(float(sg.auc(s[yt == 0], s[yt == 1])), 4)
    return {"auc_5fold": round(auc5, 4), "tpr@1%": round(tpr, 4),
            "gen_score_p50": round(float(np.median(oof[is_gen])), 3),
            "real_score_p50": round(float(np.median(oof[~is_gen])), 3),
            "lopo": aucs}


def main() -> int:
    rows = np.load(PATCH_CACHE, allow_pickle=True).item()["rows"]
    real = [dict(r) for r in rows if r["label"] == "real"]
    gen = [dict(r) for r in rows if r["label"] == "gen"]
    for r in real + gen:
        r["noise"] = round(noise_proxy(r["_rgb"]), 3)

    pr = np.array([r["noise"] for r in real])
    pg = np.array([r["noise"] for r in gen])
    print(f"颗粒代理 真人 中位 {np.median(pr):.3f}（p05 {np.percentile(pr,5):.3f} "
          f"p95 {np.percentile(pr,95):.3f}）", flush=True)
    print(f"颗粒代理 生成 中位 {np.median(pg):.3f}（p05 {np.percentile(pg,5):.3f} "
          f"p95 {np.percentile(pg,95):.3f}）  ← 生成比真人更有颗粒，捷径方向相反", flush=True)

    target = float(np.median(pr))
    hows = {}
    for r in gen:
        sm, p, how = smooth_to(r["_rgb"], target)
        r["rgb_smooth"], r["noise_smooth"] = sm, round(p, 3)
        hows[how] = hows.get(how, 0) + 1
    print(f"压颗粒完成：{hows}；压后生成中位 "
          f"{np.median([r['noise_smooth'] for r in gen]):.3f}", flush=True)

    import onnxruntime as ort
    providers = [p for p in ("CUDAExecutionProvider", "CPUExecutionProvider")
                 if p in ort.get_available_providers()]
    fs = ort.InferenceSession(str(FEAT_MODEL), providers=providers)

    a = evaluate(real, gen, fs)                       # 生成原样
    for r in gen:
        r["_rgb"] = r["rgb_smooth"]
    b = evaluate(real, gen, fs)                       # 生成压到真人颗粒水平

    res = {"noise_real": {"p50": round(float(np.median(pr)), 3),
                          "p05": round(float(np.percentile(pr, 5)), 3),
                          "p95": round(float(np.percentile(pr, 95)), 3)},
           "noise_gen": {"p50": round(float(np.median(pg)), 3),
                         "p05": round(float(np.percentile(pg, 5)), 3),
                         "p95": round(float(np.percentile(pg, 95)), 3)},
           "gen_anomaly": "生成图颗粒高于真人，故『更干净』不可能是探针的依据",
           "smooth_ops": hows,
           "gen_asis": a, "gen_smoothed": b,
           "delta_auc": round(b["auc_5fold"] - a["auc_5fold"], 4)}
    (sg.OUT_DIR / "probe-noise-match.json").write_text(
        json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"\n生成原样   5 折 AUC {a['auc_5fold']:.4f}  TPR@1% {a['tpr@1%']:.3f}  "
          f"留人最低 {min(a['lopo'].values()):.4f}", flush=True)
    print(f"生成压颗粒 5 折 AUC {b['auc_5fold']:.4f}  TPR@1% {b['tpr@1%']:.3f}  "
          f"留人最低 {min(b['lopo'].values()):.4f}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
