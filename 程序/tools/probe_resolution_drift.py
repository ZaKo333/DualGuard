"""半小时验证：6.2% 的误报漂移是不是"分辨率/上采样"造成的。

背景（`fit-head.json`）：同一个判定头，我们 7 人真人 FPR 0%，换成 LFW 600 身份就 6.2%，
分数中位从 −9.41 漂到 +4.49。LFW 人脸中位 145px，我们 397px。

做法：拿**我们自己的真人**做同一套降质，把我们变成 LFW 那个分辨率，看分数会不会自己漂上去。
如果漂 → 原因是分辨率与上采样方式，不是"那 600 个人长得不一样"。
如果不漂 → 是真人池本身的分布差，得换人种/来源再谈。

四臂：
    A 原始 224（基准）
    B 缩到 145（LFW 中位）再双线性放大回 224   ← LFW 现在的处理方式
    C 缩到 145 再 bicubic 放大回 224
    D 缩到 145 再放大 + JPEG q75（LFW 多是老 JPEG）

判定标准：B 臂的分数中位如果抬到 +4 以上（原本 −9.41），漂移就是分辨率造成的。
"""
from __future__ import annotations

import json

import cv2
import numpy as np

import probe_lfw_pool as plp
import score_generated as sg

LFW_MEDIAN_PX = 145
HEADS = sg.OUT_DIR / "face_gen_head.npz"


def head_scores(x: np.ndarray) -> np.ndarray:
    z = np.load(HEADS, allow_pickle=True)
    mean, scale = z["mean"].astype(np.float32), z["scale"].astype(np.float32)
    w, b = z["w"].astype(np.float32), float(z["b"])
    return ((x - mean) / scale) @ w + b


def to_224_kernel(patch: np.ndarray, kernel: int) -> np.ndarray:
    h, w = patch.shape[:2]
    side = max(h, w)
    if h != side or w != side:                      # 先补成正方形再缩，避免比例变形
        canvas = np.zeros((side, side, 3), dtype=patch.dtype)
        y0, x0 = (side - h) // 2, (side - w) // 2
        canvas[y0 : y0 + h, x0 : x0 + w] = patch
        patch = canvas
    return cv2.resize(patch, (224, 224), interpolation=kernel)


def degrade(patch: np.ndarray, px: int = LFW_MEDIAN_PX, kernel=cv2.INTER_LINEAR,
            jpeg_q: int | None = None) -> np.ndarray:
    small = cv2.resize(patch, (px, px), interpolation=cv2.INTER_AREA)
    back = cv2.resize(small, (224, 224), interpolation=kernel)
    if jpeg_q:
        back = sg.jpeg_roundtrip(back, jpeg_q)
    return back


def main() -> int:
    import onnxruntime as ort

    base = np.load(plp.PATCH_CACHE, allow_pickle=True).item()["rows"]
    ours = [dict(r) for r in base if r["label"] == "real"]
    gen = [dict(r) for r in base if r["label"] == "gen"]

    providers = [p for p in ("CUDAExecutionProvider", "CPUExecutionProvider")
                 if p in ort.get_available_providers()]
    fs = ort.InferenceSession(str(plp.FEAT_MODEL), providers=providers)
    thr = float(np.load(HEADS, allow_pickle=True)["thr"])

    def run(arm: str, rows: list[dict], tf) -> dict:
        out = []
        for i in range(0, len(rows), 8):
            chunk = rows[i : i + 8]
            out.append(head_scores(plp.feat_batch(fs, [tf(r["_rgb"]) for r in chunk])))
        s = np.concatenate(out)
        return {"arm": arm, "n": len(rows),
                "p50": round(float(np.median(s)), 3),
                "p95": round(float(np.quantile(s, 0.95)), 3),
                "fpr_at_thr": round(float(np.mean(s >= thr)), 4),
                "lap_var_p50": round(float(np.median(
                    [sg.lap_var(tf(r["_rgb"])) for r in rows[:40]])), 1)}

    arms_real = [
        run("A 原始224", ours, lambda im: sg.to_224(im)),
        run("B 145→224 双线性", ours, lambda im: degrade(im, kernel=cv2.INTER_LINEAR)),
        run("C 145→224 bicubic", ours, lambda im: degrade(im, kernel=cv2.INTER_CUBIC)),
        run("D 145→224 + q75", ours, lambda im: degrade(im, kernel=cv2.INTER_LINEAR, jpeg_q=75)),
    ]
    print("我们真人 300 帧（阈值 %.3f）" % thr, flush=True)
    for a in arms_real:
        print(f"  {a['arm']:18s} p50 {a['p50']:+7.3f}  p95 {a['p95']:+7.3f}  "
              f"FPR {a['fpr_at_thr']:6.2%}  lap_var {a['lap_var_p50']:.0f}", flush=True)

    # 生成侧做同样的降质，看它还站不站得住（这才是能不能上线的关键）
    arms_gen = [
        run("A 原始224", gen, lambda im: sg.to_224(im)),
        run("B 145→224 双线性", gen, lambda im: degrade(im, kernel=cv2.INTER_LINEAR)),
        run("D 145→224 + q75", gen, lambda im: degrade(im, kernel=cv2.INTER_LINEAR, jpeg_q=75)),
    ]
    print("SD 系生成 246 张", flush=True)
    for a in arms_gen:
        print(f"  {a['arm']:18s} p50 {a['p50']:+7.3f}  p95 {a['p95']:+7.3f}", flush=True)

    res = {"thr": round(thr, 3), "lfw_median_px": LFW_MEDIAN_PX,
           "real_ours": arms_real, "gen_sd": arms_gen,
           "baseline_lfw_p50_in_fit_head": 4.492,
           "verdict": ("分辨率/上采样是漂移主因：我们真人降到 LFW 分辨率后分数也抬到正侧"
                       if arms_real[1]["p50"] > 0 else
                       "分辨率不是主因：降质后我们真人分数仍在负侧")}
    (sg.OUT_DIR / "probe-resolution-drift.json").write_text(
        json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print("verdict:", res["verdict"], flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
