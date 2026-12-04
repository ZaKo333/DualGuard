"""跨生成器可分性：探针在 SD-Turbo 上训，换 SDXL / 别的生成器还分不分得开。

只有"跨生成器还能分开"才算真信号；同生成器内部 1.0000 很可能只是记住了这一家模型
的渲染风格（构图、景深、皮肤质感都同源），那不叫检测能力。

用法：
    python probe_crossgen.py                       # 只跑 SD-Turbo（自检）
    python probe_crossgen.py --add sdxl=路径        # 加一个生成器目录（里面要有 gen_manifest.csv）
    python probe_crossgen.py --add sdxl=... --add flux=...

输出：鉴真基线测试/结果/验收/crossgen-{矩阵}.json / -scores.csv
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import score_generated as sg  # noqa: E402

FEAT_MODEL = sg.WS / "_对话与产物" / "模型" / "gend_feat.onnx"
FEAT_NAME = "/head/Div_output_0"
PATCH_CACHE = sg.OUT_DIR / "_probe_patches.npz.npy"
EXTRA_CACHE = sg.OUT_DIR / "_crossgen_patches.npz.npy"


def person_of(clip: str) -> str:
    m = re.search(r"p(\d{2})", clip or "")
    return f"p{m.group(1)}" if m else "p??"


def feat_batch(fs, rgbs: list[np.ndarray]) -> np.ndarray:
    x = np.stack([((r.astype(np.float32) / 255.0 - sg.MEAN) / sg.STD).transpose(2, 0, 1)
                  for r in rgbs]).astype(np.float32)
    return fs.run([FEAT_NAME], {"pixel_values": x})[0]


def collect_dir(tag: str, root: pathlib.Path, det) -> list[dict]:
    """读一个生成器目录的 manifest，按线上口径取补丁（人脸+22% → q90 → 224）。"""
    import cv2

    man_path = root / "gen_manifest.csv"
    if not man_path.exists():                  # gen_faces_sdxl.py 落的是 gen_<tag>_manifest.csv
        cands = sorted(root.glob("gen_*_manifest.csv"))
        if not cands:
            raise SystemExit(f"{root} 里找不到 manifest")
        man_path = cands[0]
    man = sg.read_manifest(man_path)
    out: list[dict] = []
    for fn, meta in sorted(man.items()):
        p = root / "512" / fn
        if not p.exists():
            p = root / fn
        if not p.exists():
            print(f"  [!] 缺文件 {tag}/{fn}")
            continue
        src = sg.imread(p)
        if src is None:
            continue
        dets = det.detect(src)
        if not dets:
            out.append({"file": fn, "label": "gen", "source": tag, "face_px": 0.0})
            continue
        box = max(dets, key=lambda d: d[2] * d[3])
        patch = sg.face_patch(src, box)
        if patch is None:
            continue
        patch = sg.jpeg_roundtrip(patch)
        rgb = cv2.cvtColor(sg.to_224(patch), cv2.COLOR_BGR2RGB)
        out.append({"file": fn, "label": "gen", "source": tag,
                    "prompt_id": meta.get("prompt_id", "?"),
                    "face_px": float(min(patch.shape[:2])),
                    "lap_var": round(sg.lap_var(rgb), 3),
                    "_rgb": rgb})
    print(f"  {tag}: {len(out)} 张（检不出脸 {sum(1 for r in out if r.get('face_px') == 0)}）", flush=True)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--add", action="append", default=[], metavar="TAG=PATH",
                    help="额外的生成器目录，可重复")
    args = ap.parse_args()

    from client.facedet import FaceDet

    base = np.load(PATCH_CACHE, allow_pickle=True).item()["rows"]
    real = [r for r in base if r["label"] == "real"]
    sdt = [{"file": r["file"], "label": "gen", "source": "sdturbo",
            "prompt_id": r.get("prompt_id", "?"), "face_px": r.get("face_px"),
            "lap_var": r.get("lap_var"), "_rgb": r["_rgb"]}
           for r in base if r["label"] == "gen"]
    print(f"SD-Turbo {len(sdt)} / 真人 {len(real)}", flush=True)

    extras: list[dict] = []
    if args.add:
        cache = {}
        if EXTRA_CACHE.exists():
            cache = np.load(EXTRA_CACHE, allow_pickle=True).item()
        det = FaceDet()
        for spec in args.add:
            tag, _, path = spec.partition("=")
            root = pathlib.Path(path)
            if tag in cache:
                got = cache[tag]
                print(f"  {tag} 走缓存 {len(got)} 张", flush=True)
            else:
                got = collect_dir(tag, root, det)
                cache[tag] = got
            extras.extend(got)
        np.save(EXTRA_CACHE, cache, allow_pickle=True)

    live = real + sdt + extras
    live = [r for r in live if r.get("face_px")]
    print(f"合计 {len(live)}（real {sum(r['label']=='real' for r in live)}）", flush=True)

    import onnxruntime as ort
    providers = [p for p in ("CUDAExecutionProvider", "CPUExecutionProvider")
                 if p in ort.get_available_providers()]
    fs = ort.InferenceSession(str(FEAT_MODEL), providers=providers)
    for i in range(0, len(live), 8):
        chunk = live[i : i + 8]
        out = feat_batch(fs, [r["_rgb"] for r in chunk])
        for r, v in zip(chunk, out):
            r["_feat"] = v.astype(np.float32)
        if (i // 8) % 20 == 0:
            print(f"  feat {min(i + 8, len(live))}/{len(live)}", flush=True)

    X = np.stack([r["_feat"] for r in live])
    y = np.array([1 if r["label"] == "gen" else 0 for r in live])
    src = np.array([r["source"] for r in live])
    is_real = y == 0

    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    def fit(mask):
        clf = make_pipeline(StandardScaler(),
                            LogisticRegression(C=1.0, max_iter=3000, class_weight="balanced"))
        clf.fit(X[mask], y[mask])
        return clf

    tags = ["sdturbo"] + [t for t in dict.fromkeys(src[~is_real]) if t != "sdturbo"]
    res = {"n": {t: int(((src == t)).sum()) for t in tags},
           "n_real": int(is_real.sum()), "matrix": {}, "leave_one_source_out": {}}

    print("\n=== 训练→测试 矩阵（行=训练用的生成器，列=测试的生成器，AUC）===")
    for a in tags:
        row = {}
        m_tr = is_real | (src == a)
        clf = fit(m_tr)
        s = clf.decision_function(X)
        for b in tags:
            m_te = is_real | (src == b)
            yt, st = y[m_te], s[m_te]
            if yt.min() == yt.max():
                row[b] = None
                continue
            auc = float(sg.auc(st[yt == 0], st[yt == 1]))
            tpr = float(sg.tpr_at_fpr(st[yt == 0], st[yt == 1]))
            row[b] = {"auc": round(auc, 4), "tpr@1%": round(tpr, 4)}
        res["matrix"][a] = row
        print(f"  {a:10s} " + "  ".join(
            f"{b}:{(row[b]['auc'] if row[b] else float('nan')):.4f}" for b in tags), flush=True)

    for b in tags:
        m_te = is_real | (src == b)
        m_tr = ~m_te
        if len(np.unique(y[m_tr])) < 2:
            continue
        clf = fit(m_tr)
        s = clf.decision_function(X[m_te])
        yt = y[m_te]
        res["leave_one_source_out"][b] = {
            "auc": round(float(sg.auc(s[yt == 0], s[yt == 1])), 4),
            "tpr@1%": round(float(sg.tpr_at_fpr(s[yt == 0], s[yt == 1])), 4)}
        print(f"[留出 {b}] AUC {res['leave_one_source_out'][b]['auc']:.4f}")

    clf_all = fit(np.ones(len(live), bool))
    s_all = clf_all.decision_function(X)
    res["per_source_score"] = {}
    for t in tags:
        v = s_all[src == t]
        res["per_source_score"][t] = {"p50": round(float(np.median(v)), 3),
                                      "p05": round(float(np.percentile(v, 5)), 3),
                                      "p95": round(float(np.percentile(v, 95)), 3)}
    v = s_all[is_real]
    res["per_source_score"]["real"] = {"p50": round(float(np.median(v)), 3),
                                       "p05": round(float(np.percentile(v, 5)), 3),
                                       "p95": round(float(np.percentile(v, 95)), 3)}

    name = "-".join(tags)
    out_j = sg.OUT_DIR / f"crossgen-{name}.json"
    out_j.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")

    import csv
    out_c = sg.OUT_DIR / f"crossgen-{name}-scores.csv"
    with open(out_c, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["file", "label", "source", "prompt_id", "face_px", "lap_var", "probe"])
        for r, s in zip(live, s_all):
            w.writerow([r["file"], r["label"], r.get("source", ""), r.get("prompt_id", ""),
                        round(float(r["face_px"]), 1), r.get("lap_var", ""), round(float(s), 3)])
    print(f"-> {out_j.name} / {out_c.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
