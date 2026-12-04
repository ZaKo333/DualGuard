"""v2 判定头（加了公开真人负样本）在退化条件下还站不站得住？

v1 头做过四组退化对照，结论是"只对真脸补丁成立、对美颜敏感"。v2 换了负样本分布，
必须重跑同一批对照，否则换头等于把已知风险重新赌一遍。

本脚本只算分数（特征 + 指定权重），不碰线上 `face_gen_head.npz`：
    · gen 40 张：原样 / 糊 σ1 / 糊 σ2 / q60 / 视频往返 / 拍屏模拟 / 美颜 L2 / 美颜 L3
    · real 40 帧：同上（美颜对真人是关键项）
输出每格的 中位 / 最低 / 最高 与"错判数"，同时给 v1 同格分数做对照。

产物：鉴真基线测试\\结果\\验收\\probe-v2-robust.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import score_generated as sg  # noqa: E402
import multiscale_face as mf  # noqa: E402

sys.path.insert(0, str(sg.WS / "素材与源码/server/core/face"))
import generated_scorer as gs  # noqa: E402

V2 = sg.OUT_DIR / "face_gen_head_v2.npz"
N = 40
V2_THR = 0.0


def blur(p, s):
    return cv2.GaussianBlur(p, (0, 0), s)


def jpeg(p, q):
    ok, buf = cv2.imencode(".jpg", p, [int(cv2.IMWRITE_JPEG_QUALITY), q])
    return cv2.imdecode(buf, cv2.IMREAD_COLOR) if ok else p


def video_rt(p):
    h, w = p.shape[:2]
    tmp = str(sg.OUT_DIR / "_v2rt.mp4")
    vw = cv2.VideoWriter(tmp, cv2.VideoWriter_fourcc(*"mp4v"), 12, (w, h))
    for _ in range(3):
        vw.write(p)
    vw.release()
    cap = cv2.VideoCapture(tmp)
    ok, f = cap.read()
    cap.release()
    return f if ok else p


def screen(p):
    out = blur(p, 0.9)
    h, w = out.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    moire = (255 + 9 * np.sin(xx * 1.35 + yy * 0.42)).astype(np.float32)
    out = np.clip(out.astype(np.float32) * moire[..., None] / 255.0, 0, 255)
    out = out + np.random.normal(0, 2.2, out.shape)
    return jpeg(np.clip(out, 0, 255).astype(np.uint8), 60)


def beauty(p, level):
    lab = cv2.cvtColor(p, cv2.COLOR_BGR2LAB)
    ycrcb = cv2.cvtColor(p, cv2.COLOR_BGR2YCrCb)
    m = cv2.inRange(ycrcb, np.array([0, 133, 77]), np.array([255, 173, 127]))
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    m = cv2.GaussianBlur(m, (0, 0), 2).astype(np.float32)[..., None] / 255.0
    if level == 2:
        sm = cv2.bilateralFilter(cv2.bilateralFilter(p, 9, 75, 75), 9, 75, 75)
        sm = cv2.convertScaleAbs(sm, alpha=1.0, beta=4)
        sharp = cv2.addWeighted(sm, 1.5, blur(sm, 1.0), -0.5, 0)
    else:
        sm = p
        for _ in range(3):
            sm = cv2.bilateralFilter(sm, 13, 120, 120)
        sm = cv2.convertScaleAbs(sm, alpha=1.0, beta=8)
        sharp = cv2.addWeighted(sm, 1.9, blur(sm, 1.0), -0.9, 0)
    return (sharp.astype(np.float32) * m + p.astype(np.float32) * (1 - m)).astype(np.uint8)


def scores(pairs, w, b, mean, scale):
    """pairs: [(tag_key, patch)] → {key: score}"""
    out = {}
    for i in range(0, len(pairs), 8):
        chunk = pairs[i:i + 8]
        arr = np.concatenate([gs.preprocess(p) for _, p in chunk], axis=0)
        feats = SCORER.sess.run([gs.FEAT_NAME], {SCORER.input_name: arr})[0]
        sc = ((feats.astype(np.float32) - mean) / scale) @ w + b
        for (k, _), v in zip(chunk, sc):
            out[k] = float(v)
    return out


def main() -> int:
    global SCORER
    det = sg.FaceDet()
    SCORER = gs.build()

    v2 = np.load(V2, allow_pickle=True)
    h1 = np.load(gs.HEAD_NPZ, allow_pickle=True)

    gen, real = [], []
    for r in sg.build_rows(0):
        if r["label"] not in ("gen", "real"):
            continue
        img = sg.imread(r["path"])
        if img is None:
            continue
        box, _ = mf.find_face(img, det)
        if box is None:
            continue
        patch = sg.face_patch(img, box)
        if patch is None or min(patch.shape[:2]) < 200:
            continue
        (gen if r["label"] == "gen" else real).append(patch)
        if len(gen) >= N and len(real) >= N:
            break
    print(f"样本：gen {len(gen)} / real {len(real)}", flush=True)

    variants = [("原样", lambda p: p),
                ("糊 σ1", lambda p: blur(p, 1.0)),
                ("糊 σ2", lambda p: blur(p, 2.0)),
                ("q60", lambda p: jpeg(p, 60)),
                ("视频往返", video_rt),
                ("拍屏", screen),
                ("美颜 L2", lambda p: beauty(p, 2)),
                ("美颜 L3", lambda p: beauty(p, 3))]

    res = {"n_gen": len(gen), "n_real": len(real), "thr": V2_THR, "rows": []}
    for name, fn in variants:
        pairs = [(f"g{i}|{name}", jpeg(fn(p), 90)) for i, p in enumerate(gen)]
        pairs += [(f"r{i}|{name}", jpeg(fn(p), 90)) for i, p in enumerate(real)]
        s = scores(pairs, v2["w"], float(v2["b"]), v2["mean"], v2["scale"])
        s1 = scores(pairs, h1["w"], float(h1["b"]), h1["mean"], h1["scale"])
        gs_ = np.array([v for k, v in s.items() if k.startswith("g")])
        rs_ = np.array([v for k, v in s.items() if k.startswith("r")])
        g1 = np.array([v for k, v in s1.items() if k.startswith("g")])
        r1 = np.array([v for k, v in s1.items() if k.startswith("r")])
        row = {"variant": name,
               "v2_gen": [round(float(np.median(gs_)), 2), round(float(gs_.min()), 2)],
               "v2_real": [round(float(np.median(rs_)), 2), round(float(rs_.max()), 2)],
               "v2_miss": int((gs_ < V2_THR).sum()), "v2_fp": int((rs_ >= V2_THR).sum()),
               "v1_gen": [round(float(np.median(g1)), 2), round(float(g1.min()), 2)],
               "v1_real": [round(float(np.median(r1)), 2), round(float(r1.max()), 2)],
               "v1_miss": int((g1 < 0).sum()), "v1_fp": int((r1 >= 0).sum())}
        res["rows"].append(row)
        print(f"{name:6s} v2 生成 {row['v2_gen'][0]:+6.2f}/{row['v2_gen'][1]:+6.2f} "
              f"真人 {row['v2_real'][0]:+6.2f}/{row['v2_real'][1]:+6.2f} "
              f"漏 {row['v2_miss']} 误 {row['v2_fp']} ‖ "
              f"v1 生成 {row['v1_gen'][0]:+6.2f} 真人 {row['v1_real'][0]:+6.2f} "
              f"漏 {row['v1_miss']} 误 {row['v1_fp']}", flush=True)

    (sg.OUT_DIR / "probe-v2-robust.json").write_text(
        json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print("[done]", sg.OUT_DIR / "probe-v2-robust.json", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
