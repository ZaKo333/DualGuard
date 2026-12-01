"""用会议域真人样本给 SPSL 四特征建基线（mean/std），供"偏离度"提示使用。

**它不做的事**：不拟合"真/假"权重。拟合 logistic 回归需要假样本，现在一条都没有；
拿真人单类数据硬拟合，得到的系数只会把"清晰度"当"真伪"（2026-11-30 已实测：
四个量在真人 vs 屏幕翻拍之间差的是清晰度，不是真伪）。

**它做的事**：给出"这一段画面相对真人基线偏了几个 σ"。有了这个数，
- 服务端日志能直接写 `P1=-0.77 (z=-3.1)`，翻拍/强压缩一眼看出来；
- 将来假样本到位、拟合权重时，标准化用的 mean/std 已经是这条链路的真实分布，
  不用拿通用数据集的值凑。

用法：
    python tools\\calibrate_spsl.py            # 扫 视频\\L0\\*.mp4，每段 40 帧
    python tools\\calibrate_spsl.py --frames 80

产物：
    素材与源码\\configs\\spsl_baseline.json   {mean, std, n, note, per_clip}
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import cv2  # noqa: E402

from client.facedet import FaceDet  # noqa: E402
from server.core.spsl import FEATURE_NAMES, features  # noqa: E402

DATA = ROOT.parent / "鉴真基线测试"
VIDEO_L0 = DATA / "视频" / "L0"
OUT = ROOT / "configs" / "spsl_baseline.json"


def patch_of(frame, det: FaceDet):
    """取面积最大的脸，裁"脸 + 22% 边距"——与线上 `client/capture.py` 同一条公式。"""
    boxes = det.detect(frame)
    if not boxes:
        return None
    x, y, w, h, _ = max(boxes, key=lambda b: b[2] * b[3])
    pad = int(max(w, h) * 0.22)
    H, W = frame.shape[:2]
    x0, y0 = max(0, x - pad), max(0, y - pad)
    x1, y1 = min(W, x + w + pad), min(H, y + h + pad)
    if x1 - x0 < 32 or y1 - y0 < 32:
        return None
    return frame[y0:y1, x0:x1]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--frames", type=int, default=40)
    ap.add_argument("--out", default=str(OUT))
    args = ap.parse_args()

    vids = sorted(VIDEO_L0.glob("*.mp4"))
    if not vids:
        print(f"[FAIL] {VIDEO_L0} 里没有 mp4")
        return 2

    det = FaceDet()
    rows: list[dict] = []
    per_clip: dict[str, int] = {}
    for vid in vids:
        cap = cv2.VideoCapture(str(vid))
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if total <= 0:
            cap.release()
            continue
        # 均匀抽帧、跳过开头 10 秒（准备段）
        spots = np.linspace(min(total - 1, 120), total - 1, num=args.frames, dtype=int)
        got = 0
        for idx in spots:
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(idx))
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            patch = patch_of(frame, det)
            if patch is None:
                continue
            rows.append(features(patch))
            got += 1
        cap.release()
        per_clip[vid.stem] = got
        print(f"  {vid.stem}: {got} 帧", flush=True)

    if len(rows) < 20:
        print(f"[FAIL] 有效帧只有 {len(rows)}，太少（检查视频与人脸尺寸）")
        return 1

    mean, std = [], []
    for name in FEATURE_NAMES:
        vals = np.array([r[name] for r in rows], dtype=float)
        vals = vals[np.isfinite(vals)]
        mean.append(round(float(vals.mean()), 5))
        # 下限保护：std 太小会让 z 爆炸（屏幕上纹理几乎一致时会这样）
        std.append(round(float(max(vals.std(), 1e-3)), 5))

    payload = {
        "mean": mean,
        "std": std,
        "n": len(rows),
        "features": list(FEATURE_NAMES),
        "note": "会议域真人（视频\\L0）基线，仅用于偏离度提示；权重待假样本标定",
        "per_clip": per_clip,
    }
    outf = Path(args.out)
    outf.parent.mkdir(parents=True, exist_ok=True)
    outf.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n=== 真人基线（mean ± std）===")
    for name, m, s in zip(FEATURE_NAMES, mean, std):
        print(f"  {name:<14} {m:+.4f} ± {s:.4f}")
    print(f"\n样本 {len(rows)} 帧 → {outf}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
