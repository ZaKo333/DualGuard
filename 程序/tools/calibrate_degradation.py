"""标定退化等级阈值：用合成退化扫出"清晰 → 轻微 → 中度 → 重度"的分界。

跑法：`python tools/calibrate_degradation.py [--face out/face_ref.png]`

做法：拿一张真人脸，按论文口径施加**磨皮半径 = 人脸高度 × c（c=1%/2%/3%/5%）**
的双边滤波，再叠加"我们自己的管线"（缩到 384 宽 + JPEG q75），打印四个特征
与当前阈值判出的档位。

为什么要这么标定：`hf_ratio` 单独用会把 JPEG q75 也判成美颜，所以必须同时看
块效应。这张表就是"哪种组合会被判成第几档"的证据，也是以后换阈值时唯一的
回归依据——改阈值不重跑这张表，等于凭感觉调参。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from server.core.degradation import estimate, features, grade_of  # noqa: E402
from shared.imgio import imread, imwrite  # noqa: E402


def beauty(bgr: np.ndarray, radius_ratio: float) -> np.ndarray:
    """模拟磨皮：双边滤波，半径按人脸高度比例（对齐 arXiv:2509.14120 的 c 设置）。"""
    h = bgr.shape[0]
    d = max(3, int(h * radius_ratio) | 1)  # 必须是奇数
    return cv2.bilateralFilter(bgr, d=d, sigmaColor=40, sigmaSpace=max(3, d // 2))


def pipeline(bgr: np.ndarray, max_width: int = 384, quality: int = 75) -> np.ndarray:
    """复现客户端上行链路：INTER_AREA 缩放 + JPEG 编码解码。"""
    h, w = bgr.shape[:2]
    if w > max_width:
        nh = int(round(h * max_width / w))
        bgr = cv2.resize(bgr, (max_width, nh), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    if not ok:
        return bgr
    return cv2.imdecode(buf, cv2.IMREAD_COLOR)


def sharpen(bgr: np.ndarray, amount: float = 0.8) -> np.ndarray:
    """磨皮后锐化回补——真实美颜常这么做，会造出非自然高频，是陷阱。"""
    blur = cv2.GaussianBlur(bgr, (0, 0), 1.2)
    return cv2.addWeighted(bgr, 1 + amount, blur, -amount, 0)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--face", default="out/face_ref.png", help="一张真人脸（裁到脸/半身）")
    ap.add_argument("--out", default="out/degradation_calib.png", help="对比图输出")
    args = ap.parse_args()

    src = imread(args.face)
    if src is None:
        print(f"找不到人脸图：{args.face}")
        return 1
    if src.shape[0] > 320:  # 统一尺度，避免大图小图阈值不一致
        s = 320 / src.shape[0]
        src = cv2.resize(src, (int(src.shape[1] * s), 320), interpolation=cv2.INTER_AREA)

    cases: list[tuple[str, np.ndarray]] = [("原始清晰", src)]
    for c in (0.01, 0.02, 0.03, 0.05):
        cases.append((f"磨皮 c={c:.0%}", beauty(src, c)))
    cases.append(("磨皮 c=3% + 锐化补回", sharpen(beauty(src, 0.03))))
    cases.append(("我们管线 384/q75", pipeline(src)))
    for c in (0.02, 0.03, 0.05):
        cases.append((f"磨皮 c={c:.0%} + 管线", pipeline(beauty(src, c))))
    cases.append(("重降噪（大核高斯）", cv2.GaussianBlur(src, (0, 0), 2.5)))
    cases.append(("重降噪 + 管线", pipeline(cv2.GaussianBlur(src, (0, 0), 2.5))))
    cases.append(("低码率近似 q40", pipeline(src, quality=40)))

    print(f"{'场景':<26}{'hf':>8}{'mid':>8}{'blur':>8}{'edge':>8}{'blk':>7}  档位")
    print("-" * 88)
    tiles = []
    for name, img in cases:
        f = features(img)
        g = grade_of(f)
        print(f"{name:<26}{f['hf_ratio']:>8.4f}{f['mid_ratio']:>8.4f}{f['blur']:>8.3f}"
              f"{f['edge_density']:>8.4f}{f['blockiness']:>7.3f}  {g} ({estimate(img)['name']})")
        tiles.append((name, img, g))

    # 对比图：每行三张，标上档位，方便肉眼核对"判档和肉眼感觉是否一致"
    W, H = 200, 160
    rows = []
    for i in range(0, len(tiles), 3):
        row = []
        for name, img, g in tiles[i:i + 3]:
            t = cv2.resize(img, (W, H), interpolation=cv2.INTER_AREA).copy()
            cv2.rectangle(t, (0, 0), (W, 22), (0, 0, 0), -1)
            cv2.putText(t, f"G{g} {name[:18]}", (4, 15), cv2.FONT_HERSHEY_SIMPLEX,
                        0.42, (255, 255, 255), 1, cv2.LINE_AA)
            row.append(t)
        while len(row) < 3:
            row.append(np.zeros((H, W, 3), np.uint8))
        rows.append(np.hstack(row))
    sheet = np.vstack(rows)
    imwrite(args.out, sheet)
    print(f"\n对比图：{args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
