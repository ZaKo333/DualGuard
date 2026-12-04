# -*- coding: utf-8 -*-
"""给"生成人脸 vs 真人"打分，出一张可分性表。

三方对照：
  GenD        CLIP ViT-L/14 + FF++ 线性头（gend.onnx，上游原样），输出 softmax fake 概率
  频域基线    径向 FFT 高频能量比 hf_ratio / 色度高频占比 chan_hf，以及两者 + lap_var 的
              逻辑回归（5 折交叉，报 out-of-fold AUC）
  真人        7 条 L0 抽的 300 帧

两套口径，缺一不可：
  原始      生成图 512 原样；真人 512（由 200–310 px 的人脸裁切上采样而来）
  对齐后    两边都压到同一有效边长：真人用原生 224 裁切，生成图先降到配对的 face_px 再回
            224。人脸上采样会把高频抹掉，不做这一步，频域基线的 AUC 里有一半是"分辨率"。
区分度用 AUC（Mann-Whitney），另报 TPR@FPR=1%。
`lap_var` 是清晰度协变量，另给一列按它分层后的 AUC。

用法：
  python score_generated.py
  python score_generated.py --limit 50   # 试跑
  python score_generated.py --no-matched # 只跑原始口径
"""
from __future__ import annotations

import argparse
import csv
import json
import pathlib
import sys

import cv2
import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from client.facedet import FaceDet                       # noqa: E402

WS = pathlib.Path(__file__).resolve().parents[2]
L0_DIR = WS / "鉴真基线测试" / "视频" / "v2" / "L0"
PAD = 0.22          # 线上口径：人脸框四周各扩 0.22×max(w,h)
Q = 90              # 线上口径：JPEG q90
GEN = WS / "_对话与产物" / "模型" / "gen300"
REAL = WS / "_对话与产物" / "模型" / "real300"
GEND = (WS / "鉴真模型2" / "RealHuman-Detection-Suite-v2.1" / "RealHuman-Detection-Suite"
        / "rh-ai-detector" / "models" / "vision" / "gend.onnx")
OUT_DIR = WS / "鉴真基线测试" / "结果" / "验收"
OUT_CSV = OUT_DIR / "gen-separability.csv"
OUT_CSV_M = OUT_DIR / "gen-separability-matched.csv"
OUT_CSV_P = OUT_DIR / "gen-separability-patch.csv"
OUT_JSON = OUT_DIR / "gen-separability.json"

MEAN = np.array([0.48145466, 0.4578275, 0.40821073], dtype=np.float32)
STD = np.array([0.26862954, 0.26130258, 0.27577711], dtype=np.float32)
SIZE = 224


def imread(path: pathlib.Path) -> np.ndarray | None:
    buf = np.fromfile(str(path), dtype=np.uint8)
    return cv2.imdecode(buf, cv2.IMREAD_COLOR)


def to_224(img_bgr: np.ndarray) -> np.ndarray:
    interp = cv2.INTER_AREA if max(img_bgr.shape[:2]) > SIZE else cv2.INTER_CUBIC
    return cv2.resize(img_bgr, (SIZE, SIZE), interpolation=interp)


def prep(img_bgr: np.ndarray, target_px: float | None = None) -> np.ndarray:
    """→ 224 RGB。target_px 给定时先把有效分辨率降到该边长（模拟同等脸大小）。"""
    if target_px and target_px < 480:
        s = max(64, int(round(target_px)))
        small = cv2.resize(img_bgr, (s, s), interpolation=cv2.INTER_AREA)
        img_bgr = cv2.resize(small, (512, 512), interpolation=cv2.INTER_CUBIC)
    return cv2.cvtColor(to_224(img_bgr), cv2.COLOR_BGR2RGB)


def face_patch(img: np.ndarray, box) -> np.ndarray | None:
    """线上口径裁切：人脸框四周各扩 0.22×max(w,h)，原生分辨率，不缩放。"""
    h, w = img.shape[:2]
    x, y, fw, fh = box[:4]
    pad = int(round(max(fw, fh) * PAD))
    x0, y0 = max(0, int(x) - pad), max(0, int(y) - pad)
    x1, y1 = min(w, int(x + fw) + pad), min(h, int(y + fh) + pad)
    if x1 - x0 < 32 or y1 - y0 < 32:
        return None
    return img[y0:y1, x0:x1]


def jpeg_roundtrip(bgr: np.ndarray, q: int = Q) -> np.ndarray:
    ok, buf = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), q])
    return cv2.imdecode(buf, cv2.IMREAD_COLOR) if ok else bgr


def freq_feats(rgb224: np.ndarray) -> tuple[float, float]:
    """hf_ratio: 半径 >0.5·Nyquist 的幅度占比；chan_hf: Cr/Cb 同口径均值。"""
    gray = cv2.cvtColor(rgb224, cv2.COLOR_RGB2GRAY).astype(np.float32)
    h, w = gray.shape
    yy, xx = np.mgrid[0:h, 0:w]
    r = np.hypot(yy - h / 2, xx - w / 2) / np.hypot(h / 2, w / 2)
    hi = r > 0.5

    def ratio(ch: np.ndarray) -> float:
        mag = np.abs(np.fft.fftshift(np.fft.fft2(ch)))
        tot = float(mag.sum())
        return float(mag[hi].sum() / tot) if tot > 0 else 0.0

    ycrcb = cv2.cvtColor(rgb224, cv2.COLOR_RGB2YCrCb).astype(np.float32)
    return ratio(gray), 0.5 * (ratio(ycrcb[:, :, 1]) + ratio(ycrcb[:, :, 2]))


def lap_var(rgb224: np.ndarray) -> float:
    gray = cv2.cvtColor(rgb224, cv2.COLOR_RGB2GRAY)
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def load_gend():
    import onnxruntime as ort

    providers = [p for p in ("CUDAExecutionProvider", "CPUExecutionProvider")
                 if p in ort.get_available_providers()]
    return ort.InferenceSession(str(GEND), providers=providers), providers[0]


def gend_scores(sess, batch_rgb: list[np.ndarray]) -> np.ndarray:
    x = np.stack([((img.astype(np.float32) / 255.0 - MEAN) / STD).transpose(2, 0, 1)
                  for img in batch_rgb]).astype(np.float32)
    logits = sess.run(["logits"], {"pixel_values": x})[0]
    e = np.exp(logits - logits.max(axis=1, keepdims=True))
    return (e / e.sum(axis=1, keepdims=True))[:, 1]          # fake_index = 1


def read_manifest(path: pathlib.Path) -> dict[str, dict]:
    if not path.exists():
        return {}
    with open(path, encoding="utf-8-sig") as f:
        return {r["file"]: r for r in csv.DictReader(f)}


def build_rows(limit: int) -> list[dict]:
    gen_meta = read_manifest(GEN / "gen_manifest.csv")
    real_meta = read_manifest(REAL / "real_manifest.csv")
    rows = []
    for tag, folder, glob, meta, source in (
        ("gen", GEN, "g*.png", gen_meta, "sd15-turbo"),
        ("real", REAL / "512", "r*.png", real_meta, "real-l0"),
    ):
        files = sorted(folder.glob(glob))
        if meta:                                   # 只认 manifest 里有的，清掉早期试跑残留
            stray = [p.name for p in files if p.name not in meta]
            if stray:
                print(f"  [跳过] {tag} 有 {len(stray)} 个文件不在 manifest 里：{stray[:6]}")
            files = [p for p in files if p.name in meta]
        if limit:
            files = files[:limit]
        for p in files:
            m = meta.get(p.name, {})
            rows.append({"file": p.name, "label": tag, "source": source, "path": p,
                         "face_px": float(m.get("face_px") or 512.0),
                         "clip": m.get("clip", ""), "frame_idx": m.get("frame_idx", "")})
    return rows


def measure(sess, rows: list[dict], matched: bool, batch: int = 8) -> None:
    """就地打分。matched=True 时真人用原生 224、生成图降到配对的 face_px。"""
    gen = [r for r in rows if r["label"] == "gen"]
    real = [r for r in rows if r["label"] == "real"]
    if matched and gen and real:
        # 生成图按顺序配一个真人样本，用人家的脸大小当目标分辨率
        order = sorted(range(len(real)), key=lambda i: real[i]["face_px"])
        for k, r in enumerate(gen):
            r["target_px"] = real[order[k % len(order)]]["face_px"]
    for r in rows:
        src = REAL / "224" / r["file"] if (matched and r["label"] == "real") else r["path"]
        img = imread(src)
        if img is None:
            raise SystemExit(f"读不到 {src}")
        rgb = prep(img, r.get("target_px"))
        hf, chf = freq_feats(rgb)
        r.update({"_rgb": rgb, "hf_ratio": round(hf, 6), "chan_hf": round(chf, 6),
                  "lap_var": round(lap_var(rgb), 3)})

    for i in range(0, len(rows), batch):
        chunk = rows[i : i + batch]
        for r, p in zip(chunk, gend_scores(sess, [r["_rgb"] for r in chunk])):
            r["p_genD"] = round(float(p), 6)
        if (i // batch) % 20 == 0:
            print(f"  {min(i + batch, len(rows))}/{len(rows)}", flush=True)
    for r in rows:
        r.pop("_rgb", None)


def measure_patch(sess, rows: list[dict], det: FaceDet, batch: int = 8) -> None:
    """线上口径：人脸框+22% 补丁 → q90 → 224。真人回 L0 原视频按 manifest 帧号重取。"""
    caps: dict[str, "cv2.VideoCapture"] = {}
    faces = []
    for r in rows:
        if r["label"] == "real":
            clip = r["clip"]
            if clip not in caps:
                caps[clip] = cv2.VideoCapture(str(L0_DIR / clip))
            cap = caps[clip]
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(r["frame_idx"]))
            ok, frame = cap.read()
            if not ok:
                raise SystemExit(f"读不到帧 {clip}#{r['frame_idx']}")
            src = frame
        else:
            src = imread(r["path"])
            if src is None:
                raise SystemExit(f"读不到 {r['path']}")
        dets = det.detect(src)
        if not dets:
            r["_rgb"] = None
            r["face_px"] = 0.0
            continue
        box = max(dets, key=lambda d: d[2] * d[3])
        patch = face_patch(src, box)
        if patch is None:
            r["_rgb"] = None
            continue
        patch = jpeg_roundtrip(patch)
        r["face_px"] = float(min(patch.shape[:2]))
        rgb = cv2.cvtColor(to_224(patch), cv2.COLOR_BGR2RGB)
        hf, chf = freq_feats(rgb)
        r.update({"_rgb": rgb, "hf_ratio": round(hf, 6), "chan_hf": round(chf, 6),
                  "lap_var": round(lap_var(rgb), 3)})
        faces.append(r)
    for c in caps.values():
        c.release()

    for i in range(0, len(faces), batch):
        chunk = faces[i : i + batch]
        for r, p in zip(chunk, gend_scores(sess, [r["_rgb"] for r in chunk])):
            r["p_genD"] = round(float(p), 6)
        if (i // batch) % 20 == 0:
            print(f"  {min(i + batch, len(faces))}/{len(faces)}", flush=True)

    missing = [r for r in rows if r.get("_rgb") is None and "p_genD" not in r]
    if missing:
        print(f"  [跳过] {len(missing)} 张没检出脸（不计入统计）")
    for r in rows:
        r.pop("_rgb", None)


def auc(neg: np.ndarray, pos: np.ndarray) -> float:
    """pos=生成（阳性），neg=真人。rank 法，含并列修正。"""
    allv = np.concatenate([neg, pos])
    _, inv, cnt = np.unique(allv, return_inverse=True, return_counts=True)
    order = allv.argsort()
    ranks = np.empty(len(allv), dtype=float)
    ranks[order] = np.arange(1, len(allv) + 1)
    sums = np.zeros(len(cnt))
    np.add.at(sums, inv, ranks)
    ranks = (sums / cnt)[inv]
    n1, n0 = len(pos), len(neg)
    return float((ranks[-n1:].sum() - n1 * (n1 + 1) / 2) / (n1 * n0))


def tpr_at_fpr(neg: np.ndarray, pos: np.ndarray, fpr: float = 0.01) -> float:
    return float((pos >= np.quantile(neg, 1 - fpr)).mean())


def describe(neg: np.ndarray, pos: np.ndarray) -> dict:
    def q(a):
        return {"median": round(float(np.median(a)), 4),
                "p25": round(float(np.percentile(a, 25)), 4),
                "p75": round(float(np.percentile(a, 75)), 4),
                "p95": round(float(np.percentile(a, 95)), 4),
                "max": round(float(a.max()), 4)}

    return {"real": q(neg), "gen": q(pos), "auc": round(auc(neg, pos), 4),
            "tpr@fpr1%": round(tpr_at_fpr(neg, pos), 3)}


def stratified_auc(neg, pos, cov, is_neg, bins: int = 4) -> float:
    """按协变量分位分层，层内 AUC 按样本量加权（剥掉清晰度混杂）。"""
    edges = np.quantile(cov, np.linspace(0, 1, bins + 1))
    edges[0], edges[-1] = -np.inf, np.inf
    num, den = 0.0, 0
    for i in range(bins):
        m = (cov >= edges[i]) & (cov < edges[i + 1])
        n_i, p_i = neg[m[is_neg]], pos[m[~is_neg]]
        if len(n_i) < 5 or len(p_i) < 5:
            continue
        num += auc(n_i, p_i) * (len(n_i) + len(p_i))
        den += len(n_i) + len(p_i)
    return num / den if den else float("nan")


def summarise(rows: list[dict]) -> dict:
    rows = [r for r in rows if "p_genD" in r]          # patch 臂里没检出脸的不进统计
    g = lambda k: np.array([r[k] for r in rows], dtype=float)      # noqa: E731
    is_gen = np.array([r["label"] == "gen" for r in rows])
    feats = {"GenD": "p_genD", "hf_ratio": "hf_ratio", "chan_hf": "chan_hf"}
    out = {}
    for name, key in feats.items():
        v = g(key)
        out[name] = describe(v[~is_gen], v[is_gen])
        out[name]["auc_lapvar_stratified"] = round(
            stratified_auc(v[~is_gen], v[is_gen], g("lap_var"), ~is_gen), 4)
    lap = g("lap_var")
    out["lap_var(仅协变量)"] = describe(lap[~is_gen], lap[is_gen])
    out["_meta"] = {
        "n_gen": int(is_gen.sum()), "n_real": int((~is_gen).sum()),
        "lap_var_median_gen": round(float(np.median(lap[is_gen])), 2),
        "lap_var_median_real": round(float(np.median(lap[~is_gen])), 2),
        "face_px_median_gen": round(float(np.median(g("face_px")[is_gen])), 1),
        "face_px_median_real": round(float(np.median(g("face_px")[~is_gen])), 1),
    }

    try:
        from sklearn.linear_model import LogisticRegression
        from sklearn.model_selection import StratifiedKFold
        from sklearn.pipeline import make_pipeline
        from sklearn.preprocessing import StandardScaler

        X = np.column_stack([g("hf_ratio"), g("chan_hf"), np.log1p(g("lap_var"))])
        y = is_gen.astype(int)
        oof = np.zeros(len(y))
        for tr, te in StratifiedKFold(5, shuffle=True, random_state=0).split(X, y):
            m = make_pipeline(StandardScaler(), LogisticRegression(max_iter=1000))
            m.fit(X[tr], y[tr])
            oof[te] = m.predict_proba(X[te])[:, 1]
        out["频域组合(logreg 5折)"] = describe(oof[y == 0], oof[y == 1])
    except Exception as exc:                                   # noqa: BLE001
        print(f"频域组合基线失败：{exc}")
    return out


def print_table(title: str, summary: dict) -> None:
    print(f"\n=== {title} ===")
    print(f"{'指标':<22}{'AUC':>8}{'TPR@1%':>9}{'real中位':>10}{'gen中位':>10}{'gen p95':>10}")
    for k, v in summary.items():
        if k.startswith("_"):
            continue
        extra = f"   分层后 {v['auc_lapvar_stratified']:.3f}" if "auc_lapvar_stratified" in v else ""
        print(f"{k:<22}{v['auc']:>8.4f}{v['tpr@fpr1%']:>9.3f}"
              f"{v['real']['median']:>10.4f}{v['gen']['median']:>10.4f}{v['gen']['p95']:>10.4f}{extra}")
    m = summary["_meta"]
    print(f"样本 gen {m['n_gen']} / real {m['n_real']}；lap_var 中位 real "
          f"{m['lap_var_median_real']} / gen {m['lap_var_median_gen']}；"
          f"face_px 中位 real {m['face_px_median_real']}")


def write_csv(path: pathlib.Path, rows: list[dict]) -> None:
    cols = ["file", "label", "source", "p_genD", "hf_ratio", "chan_hf", "lap_var",
            "face_px", "pgen_model"]
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            r.setdefault("pgen_model", "")
            w.writerow(r)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--batch", type=int, default=8)
    ap.add_argument("--no-matched", action="store_true")
    ap.add_argument("--patch", action="store_true",
                    help="加跑线上口径一臂（人脸+22% 补丁 / q90）")
    ap.add_argument("--only-patch", action="store_true", help="只跑线上口径")
    args = ap.parse_args()

    if not GEN.exists() or not (REAL / "512").exists():
        print("缺数据：先跑 gen_faces.py 与 sample_real_faces.py")
        return 2

    sess, prov = load_gend()
    print(f"GenD 推理后端 {prov}")
    result = {}

    if not args.only_patch:
        rows = build_rows(args.limit)
        print(f"原始口径，样本 {len(rows)}")
        measure(sess, rows, matched=False, batch=args.batch)
        write_csv(OUT_CSV, rows)
        result["raw"] = summarise(rows)
        print_table("原始口径（生成 512 原样 / 真人 512）", result["raw"])

        if not args.no_matched:
            rows_m = build_rows(args.limit)
            print(f"\n分辨率对齐口径，样本 {len(rows_m)}")
            measure(sess, rows_m, matched=True, batch=args.batch)
            write_csv(OUT_CSV_M, rows_m)
            result["matched"] = summarise(rows_m)
            print_table("分辨率对齐（真人原生 224 / 生成图降到同脸大小）", result["matched"])

    if args.patch or args.only_patch:
        det = FaceDet()
        if not det.available:
            print(f"人脸检测不可用：{det.reason}")
            return 2
        rows_p = build_rows(args.limit)
        print(f"\n线上口径（脸+22% 补丁 / q90），样本 {len(rows_p)}")
        measure_patch(sess, rows_p, det, batch=args.batch)
        write_csv(OUT_CSV_P, rows_p)
        result["patch"] = summarise(rows_p)
        print_table("线上口径（人脸+22% 补丁 / JPEG q90 / 224）", result["patch"])

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(f"\nJSON {OUT_JSON}")
    for k, p in (("原始", OUT_CSV), ("对齐", OUT_CSV_M), ("线上口径", OUT_CSV_P)):
        if k in result and p.exists():
            print(f"CSV[{k}] {p}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
