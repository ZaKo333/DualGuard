"""300 张整脸生成图走我们的上行链路，量 3 号 判定头的分数分布。

为什么要自己跑一遍：3 号 的阈值 7.40 是在公开池（LFW + FairFace）上标的；我们这条
链路多两道工序——"人脸+22% 边距裁剪"和"JPEG q80（客户端上传质量）"，都可能整体
平移分数。只有把两侧都放在**同一条链路**上量出来，阈值才有意义。

真人不在这里跑：`鉴真基线测试\结果\真机帧-真人200条.csv` 是同一口径的真人侧
（会议实录 → FaceDet → 同一种补丁 → 同一个判定头）。

用法：
    python tools/calibrate_generated_head.py
    python tools/calibrate_generated_head.py --n 300 --q 80
"""
from __future__ import annotations

import argparse
import csv
import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import cv2                                          # noqa: E402
import numpy as np                                  # noqa: E402

from client.facedet import FaceDet, model_path, ascii_model_path  # noqa: E402
from probe_fake_dist import face_patch               # noqa: E402
from server.core import spsl                         # noqa: E402
from server.core.face import generated_head as gh    # noqa: E402

BASE = ROOT.parent / "鉴真基线测试"
GEN_DIR = ROOT.parent / "_对话与产物" / "模型" / "gen300"
REAL_CSV = BASE / "结果" / "真机帧-真人200条.csv"
DEFAULT_OUT = BASE / "结果" / "整脸生成-判定头.csv"


def jpeg_roundtrip(bgr: np.ndarray, q: int) -> np.ndarray | None:
    """模拟客户端上传：q80 编码再解码。不这么做，生成图会"太干净"而虚高。"""
    ok, buf = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), q])
    if not ok:
        return None
    return cv2.imdecode(buf, cv2.IMREAD_COLOR)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=str(GEN_DIR))
    ap.add_argument("--n", type=int, default=300)
    ap.add_argument("--q", type=int, default=80)
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    args = ap.parse_args()

    ok, what = gh.autoload("dry-run")
    print(f"[generated] autoload → {ok} | {what}")
    if not ok:
        return 2

    files = sorted(Path(args.dir).glob("*.png"))[: args.n]
    if not files:
        print(f"[FAIL] {args.dir} 下没有 png")
        return 2
    # FaceDet 的构造参数是 (score_thr, nms_thr, top_k)，模型路径由模块内部解析
    # （含"中文路径 → ASCII 临时副本"）；传 ascii_model_path(...) 会把 Path 当成
    # score_thr，模型静默加载失败、每张都检不到脸。
    det = FaceDet()

    rows: list[dict] = []
    no_face = 0
    too_small = 0
    for i, p in enumerate(files, 1):
        img = cv2.imdecode(np.fromfile(str(p), dtype=np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            continue
        faces = det.detect(img)
        if not faces:
            no_face += 1
            continue
        x, y, w, h, s = max(faces, key=lambda f: f[2] * f[3])
        patch = face_patch(img, (x, y, w, h, s))
        if patch is None:
            continue
        patch = jpeg_roundtrip(patch, args.q)
        if patch is None:
            continue
        res = gh.analyze(patch)
        if res.get("score") is None:
            too_small += 1
            continue
        ev = spsl.evidence(patch)
        rows.append({
            "file": p.name,
            "face_px": int(min(w, h)),
            "patch_px": int(min(patch.shape[:2])),
            "score": round(float(res["score"]), 4),
            "state": res.get("state"),
            "lap_var": round(float(ev.get("lap_var") or 0.0), 1),
        })
        if i % 50 == 0:
            print(f"  … {i}/{len(files)}")

    if not rows:
        print("[FAIL] 一条也没算出来")
        return 1

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8") as fh:
        wr = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        wr.writeheader()
        wr.writerows(rows)

    gen = np.array([r["score"] for r in rows], dtype=float)
    thr = float(gh.THR)
    print()
    print(f"写入 {out}（{len(rows)} 条；检不到脸 {no_face}，补丁过小 {too_small}）")
    print(f"  生成侧 score  p5 {np.percentile(gen,5):.2f} / 中位 {np.median(gen):.2f} "
          f"/ p95 {np.percentile(gen,95):.2f} / min {gen.min():.2f} / max {gen.max():.2f}")
    print(f"  ≥{thr:.2f} 命中 {int((gen >= thr).sum())}/{len(gen)} = {(gen>=thr).mean()*100:.1f}%")

    if REAL_CSV.exists():
        real_rows = list(csv.DictReader(io.open(REAL_CSV, encoding="utf-8")))
        real = np.array([float(r["score"]) for r in real_rows if r["score"] != ""], dtype=float)
        print()
        print(f"真人侧（{REAL_CSV.name}，{len(real)} 条）")
        print(f"  p50 {np.median(real):.2f} / p95 {np.percentile(real,95):.2f} / max {real.max():.2f}")
        print(f"  ≥{thr:.2f} 误报 {int((real >= thr).sum())}/{len(real)}")
        # 两个建议阈值：① 真人零误报（真人 max 之上一点）② 两边等距
        t1 = float(np.ceil(real.max())) + 0.5
        t2 = float(np.round((real.max() + gen.min()) / 2.0, 2))
        for name, t in (("真人零误报", t1), ("两侧中点", t2)):
            tpr = float((gen >= t).mean() * 100)
            fpr = float((real >= t).mean() * 100)
            print(f"  建议阈值【{name}】{t:.2f} → 生成检出 {tpr:.1f}% / 真人误报 {fpr:.1f}%")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
