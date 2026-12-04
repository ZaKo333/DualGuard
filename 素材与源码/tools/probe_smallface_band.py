"""200–300px 档的真人样本：靠"整帧缩小"造，而不是"把补丁缩小"。

背景：分档阈值现在是 `200:4.0 / 300:0.0`（补丁短边 <200 拒识、200–300 用 4.0、≥300 用 0.0），
但 4.0 这个数是外推出来的——L0 真人原生补丁中位 397，200–300 档几乎没有样本。

之前的 `probe_band_200_300.py` 是"好好的人脸补丁缩到 200–300"，那个过程抹掉的高频
和"摄像头本来就只给了小脸"不是一回事。这次改成更接近现实的做法：
    L0 整帧先缩小（模拟小窗口/远距离）→ 在缩小后的帧上检测人脸 → 取补丁
这样补丁就是"原生小脸"，噪声、压缩、对焦都跟现场一致。

同时给生成图做同样的缩小，看这一档两侧各自的分布，判断 4.0 是不是合理。

产物：鉴真基线测试\\结果\\验收\\probe-smallface.json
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
L0 = sg.WS / "鉴真基线测试" / "视频" / "v2" / "L0"
GEN = sg.WS / "_对话与产物" / "模型" / "gen300"
SCALES = (0.55, 0.65, 0.75)
FRAMES_PER_CLIP = 25
TARGET = 45  # 想要的 200–300 档真人样本数


def jpeg(p, q=90):
    ok, buf = cv2.imencode(".jpg", p, [int(cv2.IMWRITE_JPEG_QUALITY), q])
    return cv2.imdecode(buf, cv2.IMREAD_COLOR) if ok else p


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


def small_real(det, target=TARGET):
    """整帧缩小后检测人脸，收集短边落在 200–300 的原生补丁。

    每条视频最多取 PER_CLIP 条，保证 7 个人都进样本——只看一个人（p01）会把
    "这个人的肤色/光照恰好分得开"当成结论。
    """
    out = []
    per_clip = 0
    clips = sorted(L0.glob("*.mp4"))
    for clip in clips:
        cap = cv2.VideoCapture(str(clip))
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if total <= 0:
            cap.release()
            continue
        PER_CLIP = 15
        per_clip = 0
        for k in range(FRAMES_PER_CLIP):
            idx = int(total * (k + 0.5) / FRAMES_PER_CLIP)
            cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
            ok, frame = cap.read()
            if not ok:
                continue
            for s in SCALES:
                small = cv2.resize(frame, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
                box, _ = mf.find_face(small, det, scales=(1.0,), enhance=False)
                if box is None:
                    continue
                patch = sg.face_patch(small, box)
                if patch is None:
                    continue
                px = min(patch.shape[:2])
                if 200 <= px <= 300:
                    out.append({"file": f"{clip.name}#{idx}@s{s}", "patch": jpeg(patch),
                                "patch_px": int(px)})
                    per_clip += 1
                if per_clip >= PER_CLIP:
                    break
            if per_clip >= PER_CLIP:
                break
        cap.release()
        print(f"  {clip.name}: 本片 {per_clip} 条，累计 {len(out)} 条", flush=True)
    return out


def small_gen(det, target=60):
    out = []
    for p in sorted(GEN.glob("*.png"))[:120]:
        img = sg.imread(p)
        if img is None:
            continue
        for s in (0.42, 0.5, 0.58):
            small = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
            box, _ = mf.find_face(small, det, scales=(1.0, 1.6), enhance=False)
            if box is None:
                continue
            patch = sg.face_patch(small, box)
            if patch is None:
                continue
            px = min(patch.shape[:2])
            if 200 <= px <= 300:
                out.append({"file": f"{p.name}@s{s}", "patch": jpeg(patch), "patch_px": int(px)})
                break
        if len(out) >= target:
            break
    return out


def main() -> int:
    global SESS, INP
    det = sg.FaceDet()
    sc = gs.build()
    SESS, INP = sc.sess, sc.input_name
    v1 = np.load(gs.HEAD_NPZ, allow_pickle=True)
    v2 = np.load(V2, allow_pickle=True)

    print("[real] 整帧缩小后取原生小脸补丁", flush=True)
    real = small_real(det)
    print(f"[real] {len(real)} 条", flush=True)
    print("[gen] 同样处理生成图", flush=True)
    gen = small_gen(det)
    print(f"[gen] {len(gen)} 条", flush=True)

    rows = []
    for tag, items in (("real", real), ("gen", gen)):
        if not items:
            continue
        pairs = [(f"{tag}{i}", it["patch"]) for i, it in enumerate(items)]
        s1 = raw_scores(pairs, v1)
        s2 = raw_scores(pairs, v2)
        for i, it in enumerate(items):
            rows.append({"label": tag, "file": it["file"], "patch_px": it["patch_px"],
                         "v1": round(s1[f"{tag}{i}"], 2), "v2": round(s2[f"{tag}{i}"], 2)})

    def stat(tag, key):
        v = np.array([r[key] for r in rows if r["label"] == tag])
        if len(v) == 0:
            return None
        return {"n": int(len(v)), "p50": round(float(np.median(v)), 2),
                "p95": round(float(np.percentile(v, 95)), 2),
                "max": round(float(v.max()), 2), "min": round(float(v.min()), 2),
                "ge_0": int((v >= 0).sum()), "ge_4": int((v >= 4.0).sum())}

    res = {"scales": list(SCALES), "bands": {"200_300": {
        "real_v1": stat("real", "v1"), "real_v2": stat("real", "v2"),
        "gen_v1": stat("gen", "v1"), "gen_v2": stat("gen", "v2")}}}
    for key in ("real_v1", "real_v2", "gen_v1", "gen_v2"):
        s = res["bands"]["200_300"][key]
        if s:
            print(f"{key:8s} n={s['n']:3d} p50 {s['p50']:+6.2f} p95 {s['p95']:+6.2f} "
                  f"max {s['max']:+6.2f} min {s['min']:+6.2f} "
                  f"≥0 {s['ge_0']} ≥4.0 {s['ge_4']}", flush=True)

    (sg.OUT_DIR / "probe-smallface.json").write_text(
        json.dumps({"summary": res, "rows": rows}, ensure_ascii=False, indent=1), encoding="utf-8")
    print("[done]", sg.OUT_DIR / "probe-smallface.json", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
