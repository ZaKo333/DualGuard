"""按人脸尺寸标定退化档位阈值。

为什么必须分层：`edge_density` 与图像分辨率强相关。同一张脸缩到 96px 时，
*清晰原图* 的 edge_density 也接近 320px 时 *轻度磨皮* 的读数——用一套阈值
就会把"小而清晰"误判成"被磨皮"（我们自己的靶子就被误判过）。

产物：一张表（尺寸 × 变体 × 特征），以及每个尺寸带建议的 T_clear / T_mild。
"""

from __future__ import annotations

import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server.core.degradation import features  # noqa: E402
from shared.imgio import imread, imwrite  # noqa: E402

SRC = ROOT / "out" / "face_ref.png"
SIZES = (96, 112, 128, 160, 192, 224, 256, 288, 320)


def face_square(height: int) -> np.ndarray:
    img = imread(SRC)
    h, w = img.shape[:2]
    side = min(h, w)
    x0 = (w - side) // 2
    face = img[:, x0:x0 + side]
    return cv2.resize(face, (height, height), interpolation=cv2.INTER_AREA)


def beauty(img: np.ndarray, c_pct: float) -> np.ndarray:
    """磨皮：半径 = 脸高 × c%。口径与 tools/calibrate_degradation.py 一致。"""
    h = img.shape[0]
    r = max(1, int(round(h * c_pct / 100.0)))
    return cv2.bilateralFilter(img, d=2 * r + 1, sigmaColor=40, sigmaSpace=r * 2)


def gauss(img: np.ndarray) -> np.ndarray:
    return cv2.GaussianBlur(img, (5, 5), 1.8)


def pipeline(img: np.ndarray, width: int = 384, quality: int = 75) -> np.ndarray:
    h, w = img.shape[:2]
    if w > width:
        img = cv2.resize(img, (width, int(round(h * width / w))), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    return cv2.imdecode(buf, cv2.IMREAD_COLOR)


def variants(base: np.ndarray) -> dict[str, np.ndarray]:
    return {
        "clear": base,
        "beauty3": beauty(base, 3.0),
        "beauty5": beauty(base, 5.0),
        "gauss": gauss(base),
        "pipe": pipeline(base),
    }


def main() -> int:
    if not SRC.exists():
        print(f"[FAIL] 素材缺失：{SRC}")
        return 2

    rows = []
    print(f"{'h':>4} {'变体':<8} {'edge':>7} {'hf':>7} {'mid':>7} {'blur':>8}")
    for h in SIZES:
        base = face_square(h)
        for name, img in variants(base).items():
            f = features(img)
            rows.append((h, name, f))
            print(f"{h:>4} {name:<8} {f['edge_density']:7.4f} {f['hf_ratio']:7.4f} "
                  f"{f['mid_ratio']:7.4f} {f['blur']:8.2f}")

    # 每个尺寸带：清晰图与轻度磨皮之间的中点，作为"清晰/轻微"的分界
    bands = [(96, 128), (128, 192), (192, 288), (288, 4096)]
    print("\n建议阈值（T_clear = 清晰与 beauty3 的中点，T_mild = beauty3 与 gauss 的中点）")
    print(f"{'band':<12} {'T_clear':>8} {'T_mild':>8} {'hc_clear':>9} {'hf_beauty3':>10}")
    out = {}
    for lo, hi in bands:
        sel = [r for r in rows if lo <= r[0] < hi]
        if not sel:
            continue
        clear = float(np.mean([f["edge_density"] for h, n, f in sel if n == "clear"]))
        b3 = float(np.mean([f["edge_density"] for h, n, f in sel if n == "beauty3"]))
        b5 = float(np.mean([f["edge_density"] for h, n, f in sel if n == "beauty5"]))
        gs = float(np.mean([f["edge_density"] for h, n, f in sel if n == "gauss"]))
        t_clear = round((clear + b3) / 2, 4)
        t_mild = round((b3 + min(b5, gs)) / 2, 4)
        out[(lo, hi)] = (t_clear, t_mild)
        print(f"{lo}-{hi:<7} {t_clear:8.4f} {t_mild:8.4f} {clear:9.4f} {b3:10.4f}")

    # 可视化：每个尺寸一行，原图 / 磨皮 / 放大对照
    tiles = []
    for h in (96, 160, 256):
        row = [face_square(h), beauty(face_square(h), 3.0), beauty(face_square(h), 5.0)]
        row = [cv2.resize(t, (256, 256), interpolation=cv2.INTER_NEAREST) for t in row]
        tiles.append(np.hstack(row))
    imwrite(ROOT / "out" / "degradation_size_calib.png", np.vstack(tiles))
    print(f"\n对照图：out/degradation_size_calib.png（每行 96/160/256px，列 原图/磨皮3%/磨皮5%）")
    print(f"阈值表：{ {f'{lo}-{hi}': v for (lo, hi), v in out.items()} }")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
