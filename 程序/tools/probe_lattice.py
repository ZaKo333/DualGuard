# -*- coding: utf-8 -*-
"""验证"晶格间距"判据：合成摩尔纹 vs 真人补丁 vs 会议翻拍补丁。

合成摩尔纹的做法：画细棋盘（屏幕像素栅格），用非整数倍缩放重采样（相机采样
拍频），再缩回 256。这是屏幕上"摩尔纹"的成因，也是唯一不会被清晰度混淆的性质：
频域峰会落在等间隔的晶格上。
"""
from __future__ import annotations

import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server.core import recapture as R
from shared.imgio import imread


def lattice(peaks, tol: float = 0.12) -> float:
    """峰间距里有多少落在同一个基频的整数倍上（1.0 = 全部）。"""
    if len(peaks) < 4:
        return 0.0
    cx = cy = R.SIZE / 2.0
    ds = sorted({round(float(np.hypot(p[0] - cx, p[1] - cy)), 1) for p in peaks})
    best = 0.0
    for base in [d for d in ds if d >= 4][:6]:
        hit = sum(1 for r in ds if abs(r / base - round(r / base)) <= tol and round(r / base) >= 1)
        best = max(best, hit / len(ds))
    return best


def synth_moire(scale: float) -> np.ndarray:
    g = (np.indices((400, 400)).sum(0) % 2 * 255).astype(np.uint8)
    g = cv2.resize(g, (int(400 * scale), int(400 * scale)), interpolation=cv2.INTER_LINEAR)
    g = cv2.resize(g, (R.SIZE, R.SIZE), interpolation=cv2.INTER_AREA)
    return cv2.cvtColor(g, cv2.COLOR_GRAY2BGR)


def synth_screen_text() -> np.ndarray:
    """屏幕文字/图标：规则水平线（面板扫描结构）。"""
    img = np.full((R.SIZE, R.SIZE, 3), 240, np.uint8)
    for y in range(8, R.SIZE, 9):
        cv2.line(img, (10, y), (R.SIZE - 10, y), (20, 20, 20), 2)
    return img


def run() -> int:
    cases = [
        ("合成摩尔纹 1.37x", synth_moire(1.37)),
        ("合成摩尔纹 1.83x", synth_moire(1.83)),
        ("合成摩尔纹 2.31x", synth_moire(2.31)),
        ("屏幕横线", synth_screen_text()),
        ("真人 L0（直拍）", imread(ROOT / "out/recap_real.png")),
        ("会议翻拍（压缩后）", imread(ROOT / "out/recap_screen.png")),
    ]
    print(f"{'样本':<22}{'峰数':>5}{'lattice':>10}{'pairs':>8}")
    for tag, img in cases:
        if img is None or img.size == 0:
            print(f"{tag:<22}  读不到")
            continue
        gray, bgr = R._prep(img)
        mag, med = R._spectrum(gray)
        pk = R._peaks(mag, med, 6.0)
        pr = R._pairs(pk, R.RecaptureConfig())
        print(f"{tag:<22}{len(pk):>5}{lattice(pk):>10.2f}{pr:>8}")
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
