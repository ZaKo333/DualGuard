"""验 1 号 18:30 提的那个混淆：我们真人低 13 分，是不是 q90 编码造成的？

1 号的推断：他喂给判定头的是"链路补丁"（脸+22% → q90 → 224），LFW/FairFace 是"整图 resize 到 224"，
两者高频分布不同，而 CLIP pooled 对高频敏感 → 那 13 分可能是预处理差，不是"人"。

判别实验（我这边直接做，不用等他导样本）：
同一批 300 帧真人，出三臂
    raw   face_patch → 直接缩 224（不经 q90，等于 PNG 级）
    q90   face_patch → JPEG q90 → 缩 224（= 现在的口径）
    q60   face_patch → JPEG q60 → 缩 224（再压狠一档，看方向）
另外 FairFace 东 Asian 150 张也跑 raw/q90 两臂，看"公开池"这边 q90 能拉低多少。

结论判据：
    若 raw ≈ q90（差 <1 分）→ 编码不是原因，那 13 分就是"人/场景"；
    若 raw 明显靠右（比如 −9 → −2）→ 编码解释了一大半，阈值必须按链路口径标。
"""
from __future__ import annotations

import json

import cv2
import numpy as np

import probe_fairface_race as ff
import probe_lfw_pool as plp
import score_generated as sg

HEADS = sg.OUT_DIR / "face_gen_head.npz"


def head_scores(x: np.ndarray) -> np.ndarray:
    z = np.load(HEADS, allow_pickle=True)
    mean, scale = z["mean"].astype(np.float32), z["scale"].astype(np.float32)
    w, b = z["w"].astype(np.float32), float(z["b"])
    return ((x - mean) / scale) @ w + b


def variants(patch_bgr):
    return {
        "raw": cv2.cvtColor(sg.to_224(patch_bgr), cv2.COLOR_BGR2RGB),
        "q90": cv2.cvtColor(sg.to_224(sg.jpeg_roundtrip(patch_bgr, 90)), cv2.COLOR_BGR2RGB),
        "q60": cv2.cvtColor(sg.to_224(sg.jpeg_roundtrip(patch_bgr, 60)), cv2.COLOR_BGR2RGB),
    }


def our_patches(limit: int = 300):
    """回 L0 原视频重取 300 帧的原始补丁（未 q90）。"""
    from client.facedet import FaceDet

    base = np.load(plp.PATCH_CACHE, allow_pickle=True).item()["rows"]
    rows = [dict(r) for r in base if r["label"] == "real"][:limit]
    det = FaceDet()
    caps: dict[str, cv2.VideoCapture] = {}
    out = []
    for i, r in enumerate(rows):
        clip = r["clip"]
        if clip not in caps:
            caps[clip] = cv2.VideoCapture(str(sg.L0_DIR / clip))
        cap = caps[clip]
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(r["frame_idx"]))
        ok, frame = cap.read()
        if not ok:
            continue
        dets = det.detect(frame)
        if not dets:
            continue
        box = max(dets, key=lambda d: d[2] * d[3])
        patch = sg.face_patch(frame, box)
        if patch is None:
            continue
        out.append({"face_px": float(min(patch.shape[:2])), **variants(patch)})
        if (i + 1) % 50 == 0:
            print(f"  real patch {i+1}/{len(rows)}", flush=True)
    for c in caps.values():
        c.release()
    return out


def ff_patches(n: int = 150):
    rows = ff.collect()
    rows = [r for r in rows if r["race"] == 3][:n]
    out = []
    for r in rows:
        arr = cv2.imdecode(np.frombuffer((ff.GALLERY / r["file"]).read_bytes(), np.uint8),
                           cv2.IMREAD_COLOR)
        out.append({"face_px": r["face_px"], **variants(arr)})
    return out


def main() -> int:
    import onnxruntime as ort

    providers = [p for p in ("CUDAExecutionProvider", "CPUExecutionProvider")
                 if p in ort.get_available_providers()]
    fs = ort.InferenceSession(str(plp.FEAT_MODEL), providers=providers)
    thr = float(np.load(HEADS, allow_pickle=True)["thr"])

    res: dict = {"thr": round(thr, 3)}

    print("[1/2] 我们 300 帧真人（三臂）", flush=True)
    ours = our_patches()
    for arm in ("raw", "q90", "q60"):
        s = []
        for i in range(0, len(ours), 8):
            s.append(head_scores(plp.feat_batch(fs, [r[arm] for r in ours[i : i + 8]])))
        s = np.concatenate(s)
        res.setdefault("ours", {})[arm] = {
            "n": len(s), "p50": round(float(np.median(s)), 3),
            "p95": round(float(np.quantile(s, 0.95)), 3),
            "fpr": round(float(np.mean(s >= thr)), 4)}
        print(f"  {arm:4s} p50 {np.median(s):+7.3f}  p95 {np.quantile(s,0.95):+7.3f}  "
              f"FPR {np.mean(s >= thr):6.2%}", flush=True)

    print("[2/2] FairFace 东亚 150 张（三臂）", flush=True)
    ffrows = ff_patches()
    for arm in ("raw", "q90", "q60"):
        s = []
        for i in range(0, len(ffrows), 8):
            s.append(head_scores(plp.feat_batch(fs, [r[arm] for r in ffrows[i : i + 8]])))
        s = np.concatenate(s)
        res.setdefault("fairface_eastasian", {})[arm] = {
            "n": len(s), "p50": round(float(np.median(s)), 3),
            "p95": round(float(np.quantile(s, 0.95)), 3),
            "fpr": round(float(np.mean(s >= thr)), 4)}
        print(f"  {arm:4s} p50 {np.median(s):+7.3f}  p95 {np.quantile(s,0.95):+7.3f}  "
              f"FPR {np.mean(s >= thr):6.2%}", flush=True)

    gap_raw = res["fairface_eastasian"]["raw"]["p50"] - res["ours"]["raw"]["p50"]
    gap_q90 = res["fairface_eastasian"]["q90"]["p50"] - res["ours"]["q90"]["p50"]
    res["gap_eastasian_minus_ours"] = {"raw": round(gap_raw, 3), "q90": round(gap_q90, 3)}
    res["verdict"] = (
        "q90 不是主因：两条臂的池间差距几乎一样，13 分差来自人与场景"
        if abs(gap_raw - gap_q90) < 1.0 else
        "q90 解释了一部分：raw 臂上池间差距明显变小，阈值必须按链路口径标")
    (sg.OUT_DIR / "probe-codec-match.json").write_text(
        json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print("verdict:", res["verdict"], flush=True)
    print("gap raw/q90:", res["gap_eastasian_minus_ours"], flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
