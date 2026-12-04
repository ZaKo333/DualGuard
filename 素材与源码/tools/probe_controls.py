"""探针的反捷径对照：信号到底在脸上，还是在"场景/画幅"上。

1. bg：只取远离人脸的角落区域（不含脸）同样过 1024 维特征、同样训逻辑回归。
   如果背景也能 AUC 1.0，那探针读的是"棚拍 vs 办公室网络摄像头"，不是生成痕迹，
   face 上的 1.0 就不能当检测能力报。
2. real5x：只用真人内部（7 人 300 帧）报跨人 AUC —— 探针把"这是同一个人吗"
   和"这是生成的吗"混淆的程度。

产物：鉴真基线测试/结果/验收/probe-controls.json
"""
from __future__ import annotations

import json
import pathlib
import sys

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import score_generated as sg  # noqa: E402

FEAT_MODEL = sg.WS / "_对话与产物" / "模型" / "gend_feat.onnx"
FEAT_NAME = "/head/Div_output_0"
CACHE = sg.OUT_DIR / "_probe_patches.npz.npy"
OUT = sg.OUT_DIR / "probe-controls.json"


def corner_patch(src: np.ndarray, box, size: int = 224) -> np.ndarray | None:
    """取离人脸最远的那个角（保证不含脸），裁 size 方块。"""
    h, w = src.shape[:2]
    cx, cy = box[0] + box[2] / 2, box[1] + box[3] / 2
    s = min(size, h, w)
    cands = [(0, 0), (w - s, 0), (0, h - s), (w - s, h - s)]
    best, bestd = None, -1.0
    for x, y in cands:
        # 角块中心与人脸中心的距离
        d = ((x + s / 2 - cx) ** 2 + (y + s / 2 - cy) ** 2) ** 0.5
        if d > bestd:
            best, bestd = (x, y), d
    x, y = best
    if bestd < s:          # 脸太大、没有"远角" —— 这张跳过
        return None
    return src[y : y + s, x : x + s]


def feat_batch(fs, rgbs):
    x = np.stack([((r.astype(np.float32) / 255.0 - sg.MEAN) / sg.STD).transpose(2, 0, 1)
                  for r in rgbs]).astype(np.float32)
    return fs.run([FEAT_NAME], {"pixel_values": x})[0]


def main() -> int:
    import re

    import cv2
    import onnxruntime as ort
    from sklearn.linear_model import LogisticRegression
    from sklearn.model_selection import StratifiedKFold
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    from client.facedet import FaceDet

    live = np.load(CACHE, allow_pickle=True).item()["rows"]
    print(f"缓存样本 {len(live)}", flush=True)

    det = FaceDet()
    caps: dict[str, "cv2.VideoCapture"] = {}
    keep = []
    for r in live:
        if r["label"] == "real":
            clip = r["clip"]
            if clip not in caps:
                caps[clip] = cv2.VideoCapture(str(sg.L0_DIR / clip))
            cap = caps[clip]
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(r["frame_idx"]))
            ok, frame = cap.read()
            if not ok:
                continue
            src = frame
        else:
            src = sg.imread(sg.GEN / r["file"])
            if src is None:
                continue
        dets = det.detect(src)
        if not dets:
            continue
        box = max(dets, key=lambda d: d[2] * d[3])
        pat = corner_patch(src, box)
        if pat is None:
            continue
        pat = sg.jpeg_roundtrip(pat)
        r["_bg"] = cv2.cvtColor(sg.to_224(pat), cv2.COLOR_BGR2RGB)
        keep.append(r)
    for c in caps.values():
        c.release()
    print(f"可用 {len(keep)}（real {sum(r['label']=='real' for r in keep)}）", flush=True)

    providers = [p for p in ("CUDAExecutionProvider", "CPUExecutionProvider")
                 if p in ort.get_available_providers()]
    fs = ort.InferenceSession(str(FEAT_MODEL), providers=providers)
    for i in range(0, len(keep), 8):
        chunk = keep[i : i + 8]
        out = feat_batch(fs, [r["_bg"] for r in chunk])
        for r, v in zip(chunk, out):
            r["_f"] = v.astype(np.float32)

    X = np.stack([r["_f"] for r in keep])
    y = np.array([1 if r["label"] == "gen" else 0 for r in keep])
    clip = np.array([r.get("clip", "") for r in keep])
    person = np.array([("p" + re.search(r"p(\d{2})", r.get("clip", "")).group(1))
                       if r["label"] == "real" and re.search(r"p(\d{2})", r.get("clip", ""))
                       else "GEN" for r in keep])

    def fit(x, yy):
        clf = make_pipeline(StandardScaler(),
                            LogisticRegression(C=1.0, max_iter=3000, class_weight="balanced"))
        clf.fit(x, yy)
        return clf

    oof = np.zeros(len(keep))
    for tr, te in StratifiedKFold(5, shuffle=True, random_state=0).split(X, y):
        oof[te] = fit(X[tr], y[tr]).decision_function(X[te])

    res = {"n": int(len(keep)), "n_real": int((y == 0).sum()),
           "bg_auc_5fold": round(float(sg.auc(oof[y == 0], oof[y == 1])), 4),
           "face_auc_reference": "见 clip-linear-probe.json（1.0000）"}
    print(f"[背景块 5 折] AUC {res['bg_auc_5fold']:.4f}", flush=True)

    # 留一人
    folds = []
    for p in sorted(set(person) - {"GEN"}):
        tr = person != p
        te = (person == p) | (y == 1)
        clf = fit(X[tr], y[tr])
        s = clf.decision_function(X[te])
        yt = y[te]
        a = float(sg.auc(s[yt == 0], s[yt == 1]))
        folds.append({"hold": p, "auc": round(a, 4)})
        print(f"[背景块 lopo {p}] AUC {a:.4f}", flush=True)
    res["bg_lopo"] = {"folds": folds,
                      "auc_median": round(float(np.median([f["auc"] for f in folds])), 4)}

    # 真人内部：跨人可分性（探针把"谁"当特征的程度）
    clf = fit(X, y)
    s = clf.decision_function(X)
    inter = {}
    for p in sorted(set(person) - {"GEN"}):
        m = person == p
        inter[p] = round(float(np.median(s[m])), 3)
    res["real_person_medians"] = inter
    print("真人各人 中位分数:", inter, flush=True)

    OUT.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"-> {OUT.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
