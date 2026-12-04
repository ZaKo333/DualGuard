"""用公开真人池（LFW）当第二真人臂，检验探针是不是只在"我们那 7 个人"上有效。

为什么要做：我们真人臂只有 7 个身份、同一间办公室，生成臂是 300 个 prompt 的脸。
1.0000 可能是"这 7 张脸 vs 任何一张别的脸"的分布偏差。扩不了自录池，就用公开真人池顶。

LFW（`bitmind/lfw`，13233 张 250×250 野外抓取的人脸，1680 个身份；**研究用途许可，不分发**）
一人取一张，避免同人重复。

三种测法：
  A 我们训 → LFW 测（LFW 真人 vs 生成）：掉分说明探针只认我们那 7 个人；
  B LFW 训 → 我们测（我们真人 vs 生成）：反向泛化；
  C LFW 真人 vs 我们真人（不带生成图）：直接量两批真人的分布距离，
    这一项如果 AUC 明显偏离 0.5，说明"真人"这批本身就和 LFW 不是一个分布。
"""
from __future__ import annotations

import json
import pathlib
import re

import cv2
import numpy as np

import score_generated as sg

WS = sg.WS
LFW_PARQUET = WS / "_对话与产物" / "语料" / "lfw" / "data" / "train-00000-of-00001.parquet"
GALLERY = WS / "_对话与产物" / "语料" / "lfw" / "faces224"
PATCH_CACHE = sg.OUT_DIR / "_probe_patches.npz.npy"
FEAT_MODEL = WS / "_对话与产物" / "模型" / "gend_feat.onnx"
FEAT_NAME = "/head/Div_output_0"
N_IDENT = 600


def load_lfw(n: int = N_IDENT) -> list[dict]:
    """一人一张，最多 n 张；顺手存 224 人脸图便于回看（不进 git）。"""
    import pyarrow.parquet as pq

    GALLERY.mkdir(parents=True, exist_ok=True)
    cache = GALLERY / "index.json"
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8"))

    from client.facedet import FaceDet

    det = FaceDet()
    out: list[dict] = []
    seen: set[str] = set()
    pf = pq.ParquetFile(LFW_PARQUET)
    for batch in pf.iter_batches(batch_size=256, columns=["image", "filename"]):
        imgs = batch.column("image").to_pylist()
        names = batch.column("filename").to_pylist()
        for rec, fn in zip(imgs, names):
            ident = re.sub(r"_\d+\.jpg$", "", fn)
            if ident in seen:
                continue
            buf = np.frombuffer(rec["bytes"], dtype=np.uint8)
            src = cv2.imdecode(buf, cv2.IMREAD_COLOR)
            if src is None:
                continue
            dets = det.detect(src)
            if not dets:
                continue
            box = max(dets, key=lambda d: d[2] * d[3])
            patch = sg.face_patch(src, box)
            if patch is None:
                continue
            patch = sg.jpeg_roundtrip(patch)
            rgb = cv2.cvtColor(sg.to_224(patch), cv2.COLOR_BGR2RGB)
            ok, enc = cv2.imencode(".jpg", cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR),
                                   [cv2.IMWRITE_JPEG_QUALITY, 92])
            if ok:
                (GALLERY / f"{ident}.jpg").write_bytes(enc.tobytes())
            out.append({"file": fn, "ident": ident, "label": "real_lfw",
                        "source": "lfw", "face_px": float(min(patch.shape[:2])),
                        "lap_var": round(sg.lap_var(rgb), 3), "_rgb": rgb})
            seen.add(ident)
            if len(out) >= n:
                break
        if len(out) >= n:
            break
    for r in out:
        r.pop("_rgb", None)
    cache.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


def feat_batch(fs, rgbs: list[np.ndarray]) -> np.ndarray:
    x = np.stack([((r.astype(np.float32) / 255.0 - sg.MEAN) / sg.STD).transpose(2, 0, 1)
                  for r in rgbs]).astype(np.float32)
    return fs.run([FEAT_NAME], {"pixel_values": x})[0]


def person_of(row: dict) -> str:
    m = re.search(r"p(\d{2})", str(row.get("clip", "")))
    return "p" + m.group(1) if m else "?"


def main() -> int:
    import onnxruntime as ort
    from sklearn.linear_model import LogisticRegression
    from sklearn.model_selection import StratifiedKFold
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    base = np.load(PATCH_CACHE, allow_pickle=True).item()["rows"]
    ours = [dict(r) for r in base if r["label"] == "real"]
    gen = [dict(r) for r in base if r["label"] == "gen"]
    lfw = load_lfw()
    print(f"我们真人 {len(ours)} / 生成 {len(gen)} / LFW {len(lfw)}"
          f"（{len({r['ident'] for r in lfw})} 个身份）", flush=True)

    pr_l = np.array([r["face_px"] for r in lfw])
    print(f"LFW 人脸像素 中位 {np.median(pr_l):.0f}（我们 {np.median([r['face_px'] for r in ours]):.0f}）",
          flush=True)

    providers = [p for p in ("CUDAExecutionProvider", "CPUExecutionProvider")
                 if p in ort.get_available_providers()]
    fs = ort.InferenceSession(str(FEAT_MODEL), providers=providers)

    # LFW 的 _rgb 只存在 index.json 里的缩略图，重新解码以省内存
    for i in range(0, len(lfw), 8):
        chunk = lfw[i : i + 8]
        rgbs = []
        for r in chunk:
            b = (GALLERY / f"{r['ident']}.jpg").read_bytes()
            arr = cv2.imdecode(np.frombuffer(b, dtype=np.uint8), cv2.IMREAD_COLOR)
            rgbs.append(cv2.cvtColor(arr, cv2.COLOR_BGR2RGB))
        for r, v in zip(chunk, feat_batch(fs, rgbs)):
            r["_feat"] = v.astype(np.float32)
        if (i // 8) % 20 == 0:
            print(f"  lfw feat {min(i+8, len(lfw))}/{len(lfw)}", flush=True)

    for i in range(0, len(ours) + len(gen), 8):
        chunk = (ours + gen)[i : i + 8]
        for r, v in zip(chunk, feat_batch(fs, [r["_rgb"] for r in chunk])):
            r["_feat"] = v.astype(np.float32)

    def mk():
        return make_pipeline(StandardScaler(),
                             LogisticRegression(C=1.0, max_iter=3000, class_weight="balanced"))

    def pack(rows):
        return (np.stack([r["_feat"] for r in rows]),
                np.array([0 if str(r["label"]).startswith("real") else 1 for r in rows]))

    res: dict = {"n_ours": len(ours), "n_gen": len(gen), "n_lfw": len(lfw),
                 "lfw_files": str(GALLERY)}

    # A: 我们真人 + 生成 训练 → LFW 真人 vs 生成
    X, y = pack(ours + gen)
    clf = mk().fit(X, y)
    Xa, _ = pack(lfw + gen)
    ya = np.array([0] * len(lfw) + [1] * len(gen))
    s = clf.decision_function(Xa)
    res["A_ours_train_lfw_test"] = {
        "auc": round(float(sg.auc(s[ya == 0], s[ya == 1])), 4),
        "tpr@1%": round(float(sg.tpr_at_fpr(s[ya == 0], s[ya == 1])), 4),
        "lfw_score_p50": round(float(np.median(s[ya == 0])), 3),
        "gen_score_p50": round(float(np.median(s[ya == 1])), 3),
        "lfw_flagged_rate@0": round(float(np.mean(s[ya == 0] > 0)), 4)}

    # B: LFW + 生成 训练 → 我们真人 vs 生成
    Xb, yb = pack(lfw + gen)
    clf_b = mk().fit(Xb, yb)
    Xc, _ = pack(ours + gen)
    yc = np.array([0] * len(ours) + [1] * len(gen))
    s2 = clf_b.decision_function(Xc)
    res["B_lfw_train_ours_test"] = {
        "auc": round(float(sg.auc(s2[yc == 0], s2[yc == 1])), 4),
        "tpr@1%": round(float(sg.tpr_at_fpr(s2[yc == 0], s2[yc == 1])), 4),
        "ours_score_p50": round(float(np.median(s2[yc == 0])), 3),
        "gen_score_p50": round(float(np.median(s2[yc == 1])), 3)}

    # C: 两批真人本身分不分得开（不带生成图）
    Xd, yd = pack(ours + lfw)
    oof = np.zeros(len(yd))
    for tr, te in StratifiedKFold(5, shuffle=True, random_state=0).split(Xd, yd):
        oof[te] = mk().fit(Xd[tr], yd[tr]).decision_function(Xd[te])
    res["C_real_vs_real"] = {
        "auc_ours_vs_lfw": round(float(sg.auc(oof[yd == 0], oof[yd == 1])), 4),
        "note": "显著偏离 0.5 说明两批真人不是一个分布，A/B 的结论要打折"}

    # 附：LFW 真人里被判成生成的比例（用 A 的判定头，阈值取生成侧 1% 分位）
    thr = float(np.quantile(s[ya == 1], 0.01))
    res["A_ours_train_lfw_test"]["lfw_false_positive@gen_p01"] = round(
        float(np.mean(s[ya == 0] >= thr)), 4)
    res["A_ours_train_lfw_test"]["threshold"] = round(thr, 3)

    (sg.OUT_DIR / "probe-lfw-pool.json").write_text(
        json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    for k, v in res.items():
        if isinstance(v, dict):
            print(f"{k}: {v}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
