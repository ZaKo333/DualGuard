"""把 3 号的 300 张生成图灌进"我们自己的上传链路"，再看整脸生成轴还剩下多少。

三档输入（同一张脸、同一个补丁裁法）：
  png      原图直接裁补丁            —— 理想输入，谁都不会这么给
  jpeg     JPEG q90 往返             —— 客户端上传口径（虚拟摄像头直给的真实场景）
  h264     JPEG q90 + H.264 CRF23    —— 再经一次会议/录屏编码（拍屏或转推流）

对每一档都给出：
  - 分位数（用于定阈值）与与真人的 AUC
  - **按清晰度（lap_var）四等分后的 AUC** —— 这个数才是"它是不是在读清晰度"的判据
  - 用"真人 p95"当阈值时的检出率（生产上就是这么用的）

真样本：L0 七条真人（会议链路原样），与 genlike 基线同一批口径。

用法：python tools/calibrate_chan_full.py            # 全部 300 张
      python tools/calibrate_chan_full.py --n 60    # 先抽 60 张试跑
"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from client.facedet import FaceDet  # noqa: E402
from probe_chan_hf import face_patch  # noqa: E402
from probe_chan_reencode import h264_roundtrip, jpeg_roundtrip  # noqa: E402
from server.core import spsl  # noqa: E402

WS = ROOT.parent
GEN_DIR = WS / "_对话与产物" / "模型" / "gen300"
L0_DIR = WS / "鉴真基线测试" / "视频" / "L0"
OUT = WS / "鉴真基线测试" / "结果" / "整脸生成-全链路.csv"


def feats(img: np.ndarray) -> dict | None:
    """补丁 → (chan_hf, hf_ratio, lap_var, P1_hf_lf)。"""
    e = spsl.evidence(img)
    f = spsl.features(img)
    if not e or f.get("P1_hf_lf") is None:
        return None
    return {"chan_hf": e.get("chan_hf"), "hf_ratio": e.get("hf_ratio"),
            "lap_var": e.get("lap_var"), "P1_hf_lf": f.get("P1_hf_lf")}


def auc(pos, neg) -> float:
    """P(pos>neg) + 0.5·P(相等)。样本量小就老老实实 O(n²)，不做花活。"""
    pos = [v for v in pos if v is not None and np.isfinite(v)]
    neg = [v for v in neg if v is not None and np.isfinite(v)]
    if not pos or not neg:
        return float("nan")
    wins = 0.0
    for p in pos:
        for n in neg:
            wins += 1.0 if p > n else (0.5 if p == n else 0.0)
    return wins / (len(pos) * len(neg))


def strat_auc(pos_rows, neg_rows, key="chan_hf", by="lap_var", bins=4) -> float:
    """按清晰度分箱后各箱内算 AUC，再按样本数加权——这才是"排除清晰度"后的真实区分度。"""
    all_lap = [r[by] for r in pos_rows + neg_rows if r.get(by) is not None]
    if len(all_lap) < 8:
        return float("nan")
    qs = np.percentile(all_lap, np.linspace(0, 100, bins + 1))
    qs[0], qs[-1] = -np.inf, np.inf
    num = den = 0.0
    for i in range(bins):
        lo, hi = qs[i], qs[i + 1]
        p = [r[key] for r in pos_rows if lo <= (r.get(by) or 0) < hi]
        n = [r[key] for r in neg_rows if lo <= (r.get(by) or 0) < hi]
        if len(p) < 2 or len(n) < 2:
            continue
        a = auc(p, n)
        if np.isfinite(a):
            w = len(p) * len(n)
            num += a * w
            den += w
    return num / den if den else float("nan")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=300)
    ap.add_argument("--real-per-clip", type=int, default=10)
    args = ap.parse_args()

    det = FaceDet()

    # ---- 真样本 ----
    real: list[dict] = []
    for v in sorted(L0_DIR.glob("L0-real--*-p*.mp4")):
        cap = cv2.VideoCapture(str(v))
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if total <= 0:
            cap.release()
            continue
        for i in np.linspace(total * 0.15, total * 0.85, args.real_per_clip).astype(int):
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(i))
            ok, img = cap.read()
            if not ok:
                continue
            got = face_patch(img, det)
            if got:
                f = feats(got[0])
                if f:
                    real.append(f)
        cap.release()
    print(f"真人帧 n={len(real)}")

    # ---- 生成图三档 ----
    rows: list[dict] = []
    imgs = sorted(GEN_DIR.glob("g*.png"))[: args.n]
    for k, p in enumerate(imgs, 1):
        img = cv2.imdecode(np.fromfile(str(p), dtype=np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            continue
        got = face_patch(img, det)
        if not got:
            rows.append({"file": p.name, "stage": "no_face"})
            continue
        patch = got[0]
        for stage, im in (("png", patch),
                          ("jpeg", jpeg_roundtrip(patch)),
                          ("h264", h264_roundtrip(jpeg_roundtrip(patch)))):
            f = feats(im)
            if f:
                rows.append({"file": p.name, "stage": stage, **f})
        if k % 50 == 0:
            print(f"  … {k}/{len(imgs)}")

    # ---- 汇总 ----
    real_chan = [r["chan_hf"] for r in real if r.get("chan_hf") is not None]
    real_p95 = float(np.percentile(real_chan, 95)) if real_chan else float("nan")
    print(f"\n真人 chan_hf: p50 {np.median(real_chan):.3f} / p95 {real_p95:.3f} / n {len(real_chan)}")
    print(f"{'档':<6}{'n':>5}{'p50':>8}{'p90':>8}{'AUC':>8}{'分层AUC':>9}{'阈值检出':>9}"
          f"{'反向AUC':>9}{'反向分层':>9}")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=["file", "stage", "chan_hf", "hf_ratio",
                                           "lap_var", "P1_hf_lf"])
        w.writeheader()
        for r in rows:
            if "chan_hf" in r:
                w.writerow({k: r.get(k) for k in w.fieldnames})

    for stage in ("png", "jpeg", "h264"):
        sub = [r for r in rows if r.get("stage") == stage and r.get("chan_hf") is not None]
        if not sub:
            continue
        chan = [r["chan_hf"] for r in sub]
        a = auc(chan, real_chan)
        sa = strat_auc(sub, real)
        hit = sum(1 for v in chan if v >= real_p95) / len(chan)
        # 反向：如果生成图的色度高频反而**更低**（AUC<0.5），那"低于真人 p05"才是判据
        real_p05 = float(np.percentile(real_chan, 5))
        hit_rev = sum(1 for v in chan if v <= real_p05) / len(chan)
        print(f"{stage:<6}{len(sub):>5}{np.median(chan):>8.3f}"
              f"{np.percentile(chan, 90):>8.3f}{a:>8.3f}{sa:>9.3f}{hit:>8.1%}"
              f"{1 - a:>9.3f}{1 - sa:>9.3f}")
        if a < 0.5:
            print(f"        ↑ 反向看：生成图 chan_hf 更低，按真人 p05={real_p05:.3f} 判可检出 {hit_rev:.1%}")

    print(f"\n明细已写 {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
