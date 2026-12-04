"""把生成的人脸贴回真实帧（同样背景、同样画幅、同样镜头），再问探针分不分得开。

为什么必须做这一步：`probe_controls.py` 已经证明——只取**不含脸的背景角落**，
探针照样 AUC 1.0000。也就是说 SD-Turbo 那批 512 方图 vs 办公室网络摄像头帧，
差的是"棚拍 vs 会议室"，不是"生成 vs 真人"。任何基于这两批原始图的 1.0
都不能当检测能力报。

所以这里做等条件对照：真人帧 + 贴上去的生成脸。背景/光照/分辨率/压缩全对齐，
唯一变量是脸本身。分得开才算真信号。

产物：鉴真基线测试/结果/验收/probe-facepaste.json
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
OUT = sg.OUT_DIR / "probe-facepaste.json"
PAD = 0.22


def tight(rgb224: np.ndarray, frac: float = 0.62) -> np.ndarray:
    """只留脸心：从已经 224 的补丁再居中裁 frac，去掉羽化接缝那一圈。

    贴脸管线的椭圆羽化边界在 ~0.88 倍边长处，centric 0.62 一定切在它里面；
    真人那一臂做同样处理，两边等条件。
    """
    import cv2

    s = rgb224.shape[0]
    m = int(round(s * frac))
    o = (s - m) // 2
    return cv2.resize(rgb224[o : o + m, o : o + m], (s, s), interpolation=cv2.INTER_AREA)


def feat_batch(fs, rgbs):
    x = np.stack([((r.astype(np.float32) / 255.0 - sg.MEAN) / sg.STD).transpose(2, 0, 1)
                  for r in rgbs]).astype(np.float32)
    return fs.run([FEAT_NAME], {"pixel_values": x})[0]


def square_of(box, shape, pad: float = PAD):
    x, y, w, h = [float(v) for v in box[:4]]
    side = max(w, h) * (1 + 2 * pad)
    cx, cy = x + w / 2, y + h / 2
    x0, y0 = int(round(cx - side / 2)), int(round(cy - side / 2))
    s = int(round(side))
    H, W = shape[:2]
    # 越界就整体平移（不缩放，保持几何一致）
    x0 = min(max(x0, 0), max(W - s, 0))
    y0 = min(max(y0, 0), max(H - s, 0))
    return x0, y0, s


def paste(real, real_box, gen, gen_box):
    """把 gen 的人脸方块（含 22% 边距）缩放贴到 real 的同一位置，椭圆羽化。"""
    import cv2

    gx, gy, gs = square_of(gen_box, gen.shape)
    src = gen[gy : gy + gs, gx : gx + gs]
    if src.size == 0:
        return None
    rx, ry, rs = square_of(real_box, real.shape)
    dst = cv2.resize(src, (rs, rs), interpolation=cv2.INTER_AREA)

    out = real.copy()
    roi = out[ry : ry + rs, rx : rx + rs]
    if roi.shape[:2] != (rs, rs):
        return None
    mask = np.zeros((rs, rs), np.float32)
    cv2.ellipse(mask, (rs // 2, rs // 2), (int(rs * 0.44), int(rs * 0.50)), 0, 0, 360, 1.0, -1)
    mask = cv2.GaussianBlur(mask, (0, 0), rs * 0.035)[..., None]
    out[ry : ry + rs, rx : rx + rs] = (dst * mask + roi * (1 - mask)).astype(np.uint8)
    return out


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
    real = [r for r in live if r["label"] == "real"]
    gen = [r for r in live if r["label"] == "gen"]
    print(f"真人 {len(real)} / 生成 {len(gen)}", flush=True)

    det = FaceDet()
    caps: dict[str, "cv2.VideoCapture"] = {}
    gen_cache: dict[str, tuple] = {}
    pasted = []
    for i, r in enumerate(real):
        clip = r["clip"]
        if clip not in caps:
            caps[clip] = cv2.VideoCapture(str(sg.L0_DIR / clip))
        cap = caps[clip]
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(r["frame_idx"]))
        ok, frame = cap.read()
        if not ok:
            continue
        rb = max(det.detect(frame), key=lambda d: d[2] * d[3], default=None)
        if rb is None:
            continue
        g = gen[i % len(gen)]
        if g["file"] not in gen_cache:
            img = sg.imread(sg.GEN / g["file"])
            if img is None:
                continue
            gb = max(det.detect(img), key=lambda d: d[2] * d[3], default=None)
            gen_cache[g["file"]] = (img, gb)
        gimg, gb = gen_cache[g["file"]]
        if gb is None:
            continue
        comp = paste(frame, rb, gimg, gb)
        if comp is None:
            continue
        fbox = max(det.detect(comp), key=lambda d: d[2] * d[3], default=None)
        if fbox is None:
            continue
        pat = sg.face_patch(comp, fbox)
        if pat is None:
            continue
        pat = sg.jpeg_roundtrip(pat)
        if len(pasted) in (0, 100, 200):
            ex = OUT.parent / "facepaste_examples"
            ex.mkdir(exist_ok=True)
            ok2, buf = cv2.imencode(".jpg", comp, [int(cv2.IMWRITE_JPEG_QUALITY), 90])
            if ok2:
                buf.tofile(str(ex / f"example_{len(pasted):03d}.jpg"))
        pasted.append({"file": g["file"], "label": "gen", "clip": clip,
                       "prompt_id": g.get("prompt_id", "?"),
                       "face_px": float(min(pat.shape[:2])),
                       "rgb": cv2.cvtColor(sg.to_224(pat), cv2.COLOR_BGR2RGB)})
        if i % 50 == 0:
            print(f"  贴 {i}/{len(real)}", flush=True)
    for c in caps.values():
        c.release()
    print(f"贴好 {len(pasted)} 张", flush=True)

    reals = [{"file": r["file"], "label": "real", "clip": r["clip"],
              "face_px": r.get("face_px"), "rgb": tight(r["_rgb"])} for r in real]
    for p in pasted:
        p["rgb"] = tight(p["rgb"])
    rows = reals + pasted

    providers = [p for p in ("CUDAExecutionProvider", "CPUExecutionProvider")
                 if p in ort.get_available_providers()]
    fs = ort.InferenceSession(str(FEAT_MODEL), providers=providers)
    for i in range(0, len(rows), 8):
        chunk = rows[i : i + 8]
        out = feat_batch(fs, [r["rgb"] for r in chunk])
        for r, v in zip(chunk, out):
            r["f"] = v.astype(np.float32)

    X = np.stack([r["f"] for r in rows])
    y = np.array([1 if r["label"] == "gen" else 0 for r in rows])
    person = np.array([("p" + re.search(r"p(\d{2})", r.get("clip", "")).group(1))
                       if r["label"] == "real" and re.search(r"p(\d{2})", r.get("clip", ""))
                       else "GEN" for r in rows])

    def fit(x, yy):
        clf = make_pipeline(StandardScaler(),
                            LogisticRegression(C=1.0, max_iter=3000, class_weight="balanced"))
        clf.fit(x, yy)
        return clf

    oof = np.zeros(len(rows))
    for tr, te in StratifiedKFold(5, shuffle=True, random_state=0).split(X, y):
        oof[te] = fit(X[tr], y[tr]).decision_function(X[te])
    auc5 = float(sg.auc(oof[y == 0], oof[y == 1]))
    tpr = float(sg.tpr_at_fpr(oof[y == 0], oof[y == 1]))

    folds = []
    for p in sorted(set(person) - {"GEN"}):
        tr = person != p
        te = (person == p) | (y == 1)
        s = fit(X[tr], y[tr]).decision_function(X[te])
        yt = y[te]
        a = float(sg.auc(s[yt == 0], s[yt == 1]))
        folds.append({"hold": p, "auc": round(a, 4)})

    # GenD 头在同一批"贴脸"样本上的表现：GenD 学的是换脸融合痕迹，
    # 如果这里 AUC 突然很高，说明我这条贴脸管线留下了可见接缝，探针的 1.0 可能是读接缝。
    sess, _ = sg.load_gend()
    for i in range(0, len(rows), 8):
        chunk = rows[i : i + 8]
        for r, p in zip(chunk, sg.gend_scores(sess, [r["rgb"] for r in chunk])):
            r["p_genD"] = float(p)
    g_auc = float(sg.auc(np.array([r["p_genD"] for r in rows if r["label"] == "real"]),
                         np.array([r["p_genD"] for r in rows if r["label"] == "gen"])))

    res = {"n_real": int((y == 0).sum()), "n_pasted": int((y == 1).sum()),
           "auc_5fold": round(auc5, 4), "tpr@1%": round(tpr, 4),
           "genD_auc_same_set": round(g_auc, 4),
           "lopo": {"folds": folds,
                    "auc_median": round(float(np.median([f["auc"] for f in folds])), 4)},
           "face_px_median": {"real": round(float(np.median([r["face_px"] for r in reals
                                                             if r.get("face_px")])), 1),
                              "pasted": round(float(np.median([r["face_px"] for r in pasted])), 1)},
           "note": "等条件对照：背景/光照/画幅/压缩全部来自真人帧，唯一变量是脸"}
    OUT.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[等条件 5 折] AUC {auc5:.4f}  TPR@1% {tpr:.3f}  留人中位 "
          f"{res['lopo']['auc_median']:.4f}", flush=True)
    print(f"[同批 GenD 头] AUC {g_auc:.4f}（高=接缝可见，探针的分离可能来自接缝）", flush=True)
    print(f"face_px: real {res['face_px_median']['real']} / pasted {res['face_px_median']['pasted']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
