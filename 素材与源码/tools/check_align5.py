# -*- coding: utf-8 -*-
"""对齐 5 条：用 1 号的线上口径在本机直连 GenD 复跑，验证两套实现是否同一把尺。

1 号 12-02 的结论是"整脸生成的原图也没信号"，用的口径是
  人脸框 → 四周各扩 0.22×max(w,h) → 原生分辨率裁切 → JPEG q90 → GenD(224)
数值在 `鉴真基线测试\结果\生成人像-原图对照.csv`。

这里不经过服务端，直接走 gend.onnx，把同一批 5 张原图跑一遍：
  - 若结果和 CSV 差在 ±0.05 内 → 口径一致，我的 300 张分表可以和 1 号的数放一起比
  - 若差得多（比如 0.2 vs 0.6）→ 说明裁切/JPEG/归一化某一步不同，先对齐再谈结论

用法：python tools\check_align5.py
"""
from __future__ import annotations

import csv
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from client.facedet import FaceDet                       # noqa: E402
from tools.score_generated import gend_scores, load_gend  # noqa: E402

WS = ROOT.parent
CACHE = WS / "_对话与产物" / "模型" / "genface_原图"
REF_CSV = WS / "鉴真基线测试" / "结果" / "生成人像-原图对照.csv"
PAD = 0.22
Q = 90


def imread(path: Path):
    return cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)


def face_patch(img, box):
    h, w = img.shape[:2]
    x, y, fw, fh = box[:4]
    pad = int(round(max(fw, fh) * PAD))
    x0, y0 = max(0, int(x) - pad), max(0, int(y) - pad)
    x1, y1 = min(w, int(x + fw) + pad), min(h, int(y + fh) + pad)
    if x1 - x0 < 32 or y1 - y0 < 32:
        return None
    return img[y0:y1, x0:x1]


def to_224(bgr):
    interp = cv2.INTER_AREA if max(bgr.shape[:2]) > 224 else cv2.INTER_CUBIC
    small = cv2.resize(bgr, (224, 224), interpolation=interp)
    return cv2.cvtColor(small, cv2.COLOR_BGR2RGB)


def main() -> int:
    ref = {}
    with open(REF_CSV, encoding="utf-8-sig") as fh:
        for r in csv.DictReader(fh):
            ref[r["id"]] = r
    det = FaceDet()
    if not det.available:
        print(f"人脸检测不可用：{det.reason}")
        return 2
    sess, prov = load_gend()
    print(f"GenD 后端 {prov}；参考表 {len(ref)} 条")

    rows, diffs = [], []
    for iid, r in sorted(ref.items()):
        img = imread(CACHE / f"{iid}_full.png")
        if img is None:
            print(f"  [缺图] {iid}")
            continue
        dets = det.detect(img)
        if not dets:
            print(f"  [无脸] {iid}")
            continue
        box = max(dets, key=lambda d: d[2] * d[3])
        patch = face_patch(img, box)
        ok, buf = cv2.imencode(".jpg", patch, [int(cv2.IMWRITE_JPEG_QUALITY), Q])
        if not ok:
            continue
        patch = cv2.imdecode(buf, cv2.IMREAD_COLOR)          # 线上传过去的就是这份
        p = float(gend_scores(sess, [to_224(patch)])[0])
        mine = round(np.percentile([p], 75), 4)               # 单帧，p75 即本身
        theirs = float(r["p75_full"])
        d = mine - theirs
        diffs.append(abs(d))
        rows.append({"id": iid, "face_px": int(min(box[2], box[3])),
                     "patch_px": int(min(patch.shape[:2])),
                     "p75_mine": mine, "p75_1hao": theirs, "diff": round(d, 4)})
        print(f"  {iid}  脸 {int(min(box[2], box[3]))}px  我 {mine:.4f}  1号 {theirs:.4f}  Δ{d:+.4f}")

    if rows:
        out = WS / "鉴真基线测试" / "结果" / "验收" / "对齐5条-本地复跑.csv"
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
        print(f"\n[汇总] 平均 |Δ| {np.mean(diffs):.4f}，最大 |Δ| {np.max(diffs):.4f}；"
              f"我的中位 {np.median([r['p75_mine'] for r in rows]):.4f}")
        print(f"[写出] {out}")
        print("判定：" + ("口径一致（±0.05 内）" if np.max(diffs) <= 0.05 else "口径不一致，需先对齐"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
