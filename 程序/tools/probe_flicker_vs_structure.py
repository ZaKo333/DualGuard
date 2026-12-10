# -*- coding: utf-8 -*-
"""把"拍屏"与"人真的在动"分开：配准后分别量平坦区闪烁与特征区变化。

思路（2026-12-01 与用户定的方向）：
- 手机举着拍一定会晃，所以"整幅有没有动"不能当判据；
- 先做平移配准（相位相关），把晃动消掉；
- 配准后的残差分两块看：
  * **平坦区**（两颊、额头）：真人几乎不变；屏幕刷新 + 相机拍频会在这里闪烁（摩尔纹跳变）；
  * **特征区**（眼、嘴）：真人会眨眼/说话；静止照片**几乎不变**（摩尔纹是全局的，
    在特征区被强边掩住，幅度小得多）。
所以：`feature_motion ≈ 0 且 flat_flicker > 0` → 拍到的是照片；
      `feature_motion > 0` → 这张脸在自己动（真人或 AI 视频）。

输出每条样本一行：`flat`、`feature`、比值。
"""
from __future__ import annotations

import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from client.facedet import FaceDet  # noqa: E402
from tools.probe_screen_vs_digital import face_patch  # noqa: E402

VID = ROOT.parent / "鉴真基线测试" / "视频"


def regions(h: int, w: int):
    """返回（平坦区掩膜、特征区掩膜），坐标都是补丁内归一化。"""
    flat = np.zeros((h, w), np.uint8)
    feat = np.zeros((h, w), np.uint8)
    for x0, x1 in ((0.16, 0.34), (0.66, 0.84)):
        cv2.rectangle(flat, (int(x0 * w), int(0.55 * h)), (int(x1 * w), int(0.80 * h)), 1, -1)
    cv2.rectangle(flat, (int(0.34 * w), int(0.12 * h)), (int(0.66 * w), int(0.24 * h)), 1, -1)
    cv2.rectangle(feat, (int(0.25 * w), int(0.30 * h)), (int(0.75 * w), int(0.45 * h)), 1, -1)
    cv2.rectangle(feat, (int(0.35 * w), int(0.70 * h)), (int(0.65 * w), int(0.86 * h)), 1, -1)
    return flat.astype(bool), feat.astype(bool)


def residual(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """先平移配准，再返回残差图（float32 灰度）。"""
    ga = cv2.cvtColor(a, cv2.COLOR_BGR2GRAY).astype(np.float32)
    gb = cv2.cvtColor(b, cv2.COLOR_BGR2GRAY).astype(np.float32)
    (dx, dy), _ = cv2.phaseCorrelate(ga, gb)
    M = np.float32([[1, 0, -dx], [0, 1, -dy]])
    gb2 = cv2.warpAffine(gb, M, (gb.shape[1], gb.shape[0]), flags=cv2.INTER_LINEAR,
                         borderMode=cv2.BORDER_REPLICATE)
    return np.abs(ga - gb2)


def run(path: Path, fps: float = 10.0) -> dict | None:
    det = FaceDet()
    cap = cv2.VideoCapture(str(path))
    src = cap.get(cv2.CAP_PROP_FPS) or 30.0
    step = max(1, int(round(src / fps)))
    prev, flat_m, feat_m = None, None, None
    fl, fe = [], []
    i = 0
    while True:
        ok, fr = cap.read()
        if not ok:
            break
        if i % step == 0:
            patch = face_patch(fr, det)
            if patch is not None:
                h, w = patch.shape[:2]
                if flat_m is None or flat_m.shape != (h, w):
                    flat_m, feat_m = regions(h, w)
                if prev is not None and prev.shape == patch.shape:
                    r = residual(prev, patch)
                    fl.append(float(r[flat_m].mean()))
                    fe.append(float(r[feat_m].mean()))
                prev = patch
        i += 1
    cap.release()
    if not fe:
        return None
    return {"name": path.stem, "pairs": len(fe),
            "flat": float(np.median(fl)), "feature": float(np.median(fe))}


def main() -> int:
    targets = []
    for pat, label in ((VID / "R1", "R1 拍屏(AI视频)"), (VID / "L0", "L0 真人直拍")):
        for p in sorted(pat.glob("*.mp4")):
            targets.append((label, p))
    print(f"{'样本':<34}{'类':<16}{'对数':>5}{'flat':>8}{'feature':>9}{'比值':>8}")
    for label, p in targets:
        r = run(p)
        if not r:
            continue
        ratio = r["flat"] / max(r["feature"], 1e-6)
        print(f"{r['name'][:33]:<34}{label:<16}{r['pairs']:>5}"
              f"{r['flat']:>8.3f}{r['feature']:>9.3f}{ratio:>8.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
