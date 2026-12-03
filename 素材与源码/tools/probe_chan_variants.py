"""比几种"色度高频"定义，看哪一种在线上口径下真能分开整脸生成（分层后不掉）。

背景：我自己那版（色度高频能量 ÷ Y 高频能量）在会议域 AUC 0.73、**按 lap_var 分层后只剩 0.54**
（等于没有），而 3 号报的是 0.782 / 0.707。差在定义还是差在样本口径，必须先分清楚，
否则把 0.54 的东西接进产品就是自欺。

四种定义（都在 128×128、Hann 窗、r>0.35·rmax 为高频带）：
  V1 = hf(Cb)+hf(Cr) / hf(Y)              ← 我原来那版
  V2 = (hf(Cb)+hf(Cr)) / (all(Cb)+all(Cr)) ← 色度自身的"高频占比"
  V3 = hf_lf(Cb)+hf_lf(Cr) 的均值          ← 色度版的 P1
  V4 = mean|F| 高频带（Cb+Cr） / mean|F| 高频带（Y）

用法：python tools/probe_chan_variants.py --gen-n 60 --real-n 60
"""

from __future__ import annotations

import argparse
import statistics as st
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from client.facedet import FaceDet  # noqa: E402
from probe_chan_hf import auc, face_patch, stratified_auc  # noqa: E402

WS = ROOT.parent
GEN_DIR = WS / "_对话与产物" / "模型" / "gen300"
L0_DIR = WS / "鉴真基线测试" / "视频" / "L0"
SIZE = 128


def _spec(channel: np.ndarray) -> np.ndarray:
    f = channel.astype(np.float32)
    f -= f.mean()
    w = np.outer(np.hanning(SIZE), np.hanning(SIZE)).astype(np.float32)
    return np.abs(np.fft.fftshift(np.fft.fft2(f * w)))


def _radii() -> np.ndarray:
    yy, xx = np.mgrid[0:SIZE, 0:SIZE]
    r = np.hypot(yy - SIZE / 2, xx - SIZE / 2)
    return r / float(r.max())


def variants(patch_bgr: np.ndarray) -> dict[str, float]:
    bgr = cv2.resize(patch_bgr, (SIZE, SIZE), interpolation=cv2.INTER_AREA)
    ycc = cv2.cvtColor(bgr, cv2.COLOR_BGR2YCrCb)
    R = _radii()
    hi = R > 0.35
    specs = [_spec(ycc[:, :, i]) for i in range(3)]
    y_hf = specs[0][hi].sum() + 1e-6
    c_hf = specs[1][hi].sum() + specs[2][hi].sum()
    c_all = specs[1].sum() + specs[2].sum() + 1e-6
    out = {
        "V1_chromaOverY": c_hf / y_hf,
        "V2_chromaFlat": c_hf / c_all,
    }
    parts = []
    for i in (1, 2):
        m = specs[i]
        lo = m[R < 0.15].sum() + 1e-6
        parts.append(np.log((m[hi].sum() + 1e-6) / lo))
    out["V3_chromaHfLf"] = float(np.mean(parts))
    out["V4_meanMag"] = float((specs[1][hi].mean() + specs[2][hi].mean()) / (specs[0][hi].mean() + 1e-6))
    return out


def collect(gen_n: int, real_n: int) -> list[dict]:
    det = FaceDet()
    rows: list[dict] = []
    for p in sorted(GEN_DIR.glob("g*.png"))[:gen_n]:
        img = cv2.imdecode(np.fromfile(str(p), dtype=np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            continue
        got = face_patch(img, det)
        if not got:
            continue
        rows.append({"label": "gen", **variants(got[0])})
    vids = sorted(L0_DIR.glob("L0-real--*-p*.mp4"))
    per = max(4, real_n // max(1, len(vids)))
    for v in vids:
        cap = cv2.VideoCapture(str(v))
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if total <= 0:
            cap.release()
            continue
        for i in np.linspace(int(total * 0.15), int(total * 0.85), per).astype(int):
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(i))
            ok, img = cap.read()
            if not ok:
                continue
            got = face_patch(img, det)
            if got:
                rows.append({"label": "real", **variants(got[0])})
        cap.release()
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gen-n", type=int, default=60)
    ap.add_argument("--real-n", type=int, default=60)
    args = ap.parse_args()

    rows = collect(args.gen_n, args.real_n)
    gen = [r for r in rows if r["label"] == "gen"]
    real = [r for r in rows if r["label"] == "real"]
    print(f"生成 {len(gen)} / 真人 {len(real)}\n")
    print(f"{'定义':16s} {'真人中位':>10s} {'生成中位':>10s} {'AUC':>8s} {'分层后':>8s}")
    for key in ("V1_chromaOverY", "V2_chromaFlat", "V3_chromaHfLf", "V4_meanMag"):
        g = [r[key] for r in gen]
        rl = [r[key] for r in real]
        a = auc(g, rl)
        sa = stratified_auc(g, rl, (g, rl))
        print(f"{key:16s} {st.median(rl):10.4f} {st.median(g):10.4f} {a:8.4f} {sa:8.4f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
