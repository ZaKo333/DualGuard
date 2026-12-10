"""把 b02 那个"高分真人"拆开看：换几种预处理，看哪一步把它拉下来。

背景：b02 是真人，GenD p75 0.760，而 b01 只有 0.452。它原片只有 12% 帧判 grade2，
所以不是"糊"——那么问题就落在肤色/对比/白平衡这类色彩统计上。
做法：对同一条片子的同一批补丁，套不同预处理各送一次，比较 p75 变化；
同时拿假样本（A_换脸/FF/F/B）做对照，确认某种处理**不是靠整体降分**换来的。

判据：一个好变换应该把 b02 拉低，同时让假样本保持在高位（间隔变大）。

用法：
    python tools/dig_b02.py
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.probe_face_variants import (  # noqa: E402
    GEN_URL,
    from_video,
    p75_of,
    v_clahe,
    v_native,
    v_sharp,
)


def v_desat(p: np.ndarray, k: float = 0.6) -> np.ndarray:
    """降饱和：b02 如果靠"过饱和肤色"骗过模型，这条会把它拉下来。"""
    hsv = cv2.cvtColor(p, cv2.COLOR_BGR2HSV).astype(np.float32)
    hsv[..., 1] *= k
    return cv2.cvtColor(np.clip(hsv, 0, 255).astype(np.uint8), cv2.COLOR_HSV2BGR)


def v_gray_world(p: np.ndarray) -> np.ndarray:
    """灰度世界白平衡：抵消偏暖的室内灯。"""
    f = p.astype(np.float32)
    means = f.reshape(-1, 3).mean(axis=0)
    grey = means.mean()
    f *= (grey / (means + 1e-6)).reshape(1, 1, 3)
    return np.clip(f, 0, 255).astype(np.uint8)


def v_gamma(p: np.ndarray, g: float = 0.85) -> np.ndarray:
    """伽马：g<1 提亮暗部。室内偏暗时皮肤细节会被压掉。"""
    lut = np.array([((i / 255.0) ** g) * 255 for i in range(256)], dtype=np.uint8)
    return cv2.LUT(p, lut)


VARIANTS = {
    "native": v_native,
    "sharp": v_sharp,
    "clahe": v_clahe,
    "desat0.6": lambda p: v_desat(p, 0.6),
    "grayworld": v_gray_world,
    "gamma0.85": lambda p: v_gamma(p, 0.85),
}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=8)
    args = ap.parse_args()

    video_dir = ROOT.parent / "鉴真基线测试" / "视频"
    targets = [
        ("b02(高)", video_dir / "B" / "B-real--02b_src-b02.mp4"),
        ("b01(低)", video_dir / "B" / "B-real--01_src-b01.mp4"),
        ("p03(高)", video_dir / "L0" / "L0-real--03_office-p03.mp4"),
        ("p04(中)", video_dir / "L0" / "L0-real--04_office-p04.mp4"),
    ]
    fakes = []
    for pat in ("A_换脸", "FF", "F_换脸换声", "B_换口型换声"):
        cand = sorted((video_dir / "AI视频").rglob("*.mp4"))
        hit = [p for p in cand if pat in str(p)]
        if hit:
            fakes.append((f"假·{pat}", hit[0]))

    key = None
    from tools.probe_fake_dist import read_key
    key = read_key()

    rows: list[tuple[str, dict[str, float]]] = []
    for name, path in targets + fakes:
        if not Path(path).exists():
            print(f"[跳过] {name}：{path} 不存在")
            continue
        patches, face_px = from_video(str(path), args.n)
        if not patches:
            print(f"[跳过] {name}：没采到补丁")
            continue
        res: dict[str, float] = {}
        for vname, fn in VARIANTS.items():
            res[vname], _ = p75_of([fn(p) for p in patches], key)
        rows.append((name, res))
        print(f"{name:14s} face {face_px:3d}px  " + "  ".join(f"{k} {v:.3f}" for k, v in res.items()))

    if not rows:
        return 1

    print("\n=== 汇总（每列 = 该处理下该类的 p75 中位）===")
    real = [r for r in rows if not r[0].startswith("假")]
    fake = [r for r in rows if r[0].startswith("假")]
    header = "处理".ljust(12) + "真人中位".rjust(10) + "假人中位".rjust(10) + "间隔".rjust(10)
    print(header)
    for vname in VARIANTS:
        r = float(np.median([x[1][vname] for x in real])) if real else float("nan")
        f = float(np.median([x[1][vname] for x in fake])) if fake else float("nan")
        print(f"{vname:<12s}{r:>10.3f}{f:>10.3f}{f - r:>10.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
