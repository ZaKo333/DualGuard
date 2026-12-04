"""200–300px 交界档：v1 与 v2 在同一批补丁上的表现差多少？

为什么单测这一档：闸门把 200px 当"最低标定下限"，而线上拒识阈值/补丁尺寸的关系在
v1 上是"整体平移、间隔不变"；v2 换过负样本后真人上限从 +0.46 掉到 −5.09，
但小脸放大那条路只验过 v1，交界档最容易翻。

两条轴各测一遍：
    · 尺寸轴：同一张脸缩到 350/300/250/200（INTER_AREA）+ q90，看分数怎么走
    · 放大轴：真人补丁先缩到 110/90（模拟小脸），再放大到 160/200/224，看"放大"本身把分数抬高多少
两张头（线上 v1 + 候选 v2）并排，阈值都是 0.0。

产物：鉴真基线测试\\结果\\验收\\probe-band.json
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
CACHE = sg.OUT_DIR / "_band_patches.npz"
N = 40
THR = 0.0


def jpeg(p, q=90):
    ok, buf = cv2.imencode(".jpg", p, [int(cv2.IMWRITE_JPEG_QUALITY), q])
    return cv2.imdecode(buf, cv2.IMREAD_COLOR) if ok else p


def resize(p, px):
    """把补丁短边缩到 px（保持比例），再补成正方形交给 scorer。"""
    h, w = p.shape[:2]
    s = px / float(min(h, w))
    q = cv2.resize(p, (max(1, int(round(w * s))), max(1, int(round(h * s)))),
                   interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_LINEAR)
    return jpeg(q)


def shrink_then_grow(p, small, out):
    """先缩到 small 模拟"小脸"，再放大到 out —— 线上小窗口那条路。"""
    h, w = p.shape[:2]
    s1 = small / float(min(h, w))
    tiny = cv2.resize(p, (max(1, int(round(w * s1))), max(1, int(round(h * s1)))),
                      interpolation=cv2.INTER_AREA)
    return resize(tiny, out)


def raw_scores(pairs, hd):
    out = {}
    for i in range(0, len(pairs), 8):
        chunk = pairs[i:i + 8]
        arr = np.concatenate([gs.preprocess(p) for _, p in chunk], axis=0)
        feats = SESS.run([gs.FEAT_NAME], {INP: arr})[0].astype(np.float32)
        sc = ((feats - hd["mean"]) / hd["scale"]) @ hd["w"] + float(hd["b"])
        for (k, _), v in zip(chunk, sc):
            out[k] = float(v)
    return out


def build_patches(det):
    if CACHE.exists():
        z = np.load(CACHE, allow_pickle=True)
        gen = [z[k] for k in z.files if k.startswith("g")]
        real = [z[k] for k in z.files if k.startswith("r")]
        if len(gen) >= N and len(real) >= N:
            return gen[:N], real[:N]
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
        if patch is None or min(patch.shape[:2]) < 300:
            continue
        (gen if r["label"] == "gen" else real).append(patch)
        if len(gen) >= N and len(real) >= N:
            break
    np.savez_compressed(CACHE, **{f"g{i}": p for i, p in enumerate(gen)},
                        **{f"r{i}": p for i, p in enumerate(real)})
    return gen, real


def main() -> int:
    global SESS, INP
    det = sg.FaceDet()
    scorer = gs.build()
    SESS, INP = scorer.sess, scorer.input_name
    v1 = np.load(gs.HEAD_NPZ, allow_pickle=True)
    v2 = np.load(V2, allow_pickle=True)

    gen, real = build_patches(det)
    print(f"补丁：gen {len(gen)} / real {len(real)}（短边中位 "
          f"{np.median([min(p.shape[:2]) for p in gen]):.0f} / "
          f"{np.median([min(p.shape[:2]) for p in real]):.0f}）", flush=True)

    cases = [("原样", lambda p: jpeg(p)),
             ("250px", lambda p: resize(p, 250)),
             ("230px", lambda p: resize(p, 230)),
             ("200px", lambda p: resize(p, 200)),
             ("190px", lambda p: resize(p, 190)),
             ("90→160", lambda p: shrink_then_grow(p, 90, 160)),
             ("110→200", lambda p: shrink_then_grow(p, 110, 200))]

    res = {"n_gen": len(gen), "n_real": len(real), "thr": THR, "rows": []}
    for name, fn in cases:
        pairs = [(f"g{i}", fn(p)) for i, p in enumerate(gen)]
        pairs += [(f"r{i}", fn(p)) for i, p in enumerate(real)]
        s2 = raw_scores(pairs, v2)
        s1 = raw_scores(pairs, v1)
        g2 = np.array([v for k, v in s2.items() if k[0] == "g"])
        r2 = np.array([v for k, v in s2.items() if k[0] == "r"])
        g1 = np.array([v for k, v in s1.items() if k[0] == "g"])
        r1 = np.array([v for k, v in s1.items() if k[0] == "r"])
        row = {"case": name,
               "v2_gen": [round(float(np.median(g2)), 2), round(float(g2.min()), 2)],
               "v2_real": [round(float(np.median(r2)), 2), round(float(r2.max()), 2)],
               "v2_miss": int((g2 < THR).sum()), "v2_fp": int((r2 >= THR).sum()),
               "v1_gen": [round(float(np.median(g1)), 2), round(float(g1.min()), 2)],
               "v1_real": [round(float(np.median(r1)), 2), round(float(r1.max()), 2)],
               "v1_miss": int((g1 < THR).sum()), "v1_fp": int((r1 >= THR).sum())}
        res["rows"].append(row)
        print(f"{name:8s} v2 生成 {row['v2_gen'][0]:+6.2f}/{row['v2_gen'][1]:+6.2f} "
              f"真人 {row['v2_real'][0]:+6.2f}/{row['v2_real'][1]:+6.2f} "
              f"漏 {row['v2_miss']:2d} 误 {row['v2_fp']:2d} ‖ "
              f"v1 生成 {row['v1_gen'][0]:+6.2f}/{row['v1_gen'][1]:+6.2f} "
              f"真人 {row['v1_real'][0]:+6.2f}/{row['v1_real'][1]:+6.2f} "
              f"漏 {row['v1_miss']:2d} 误 {row['v1_fp']:2d}", flush=True)

    (sg.OUT_DIR / "probe-band.json").write_text(
        json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print("[done]", sg.OUT_DIR / "probe-band.json", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
