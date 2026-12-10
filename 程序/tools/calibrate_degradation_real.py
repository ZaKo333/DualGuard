"""用**真实会议画面**定标退化阈值（此前用的是本地干净 PNG，偏严）。

为什么需要这一份：2026-11-29 真机测试里，对面把美颜全关（磨皮 0），服务端仍然报
`grades {0:17, 1:213, 2:68}`。逐层拆开看，罪魁不是美颜，而是**会议软件自己的
H.264 编码**：同一张脸从 720p 降到 384 宽之后，`edge_density` 从 0.156 掉到 0.074，
刚好落进"轻微平滑"的带子里。也就是说，旧阈值量到的其实是"会议 + 我们管线"的
低通，而不是对方的磨皮。

做法：从真实会议帧里检出人脸 → 裁出「脸 + 边距」→ 缩到各个尺寸档 → 过一遍我们
的 JPEG 管线 → 分别算 clear / beauty3 / beauty5 / gauss 的 edge_density，得到
"真实画面在每档的自然下限"。阈值按它定，而不是按实验室 PNG 定。

用法：
    python tools\\calibrate_degradation_real.py --src out\\meeting_now.png
    python tools\\calibrate_degradation_real.py --hwnd 1183836   # 现抓一帧
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from client.facedet import FaceDet  # noqa: E402
from server.core.degradation import features  # noqa: E402
from shared.imgio import imread, imwrite  # noqa: E402

SIZES = (96, 112, 128, 160, 192, 224, 256, 288, 320)
MARGIN = 0.6  # 与人脸裁脸一致：脸框四周各扩 30%


def face_crop(img: np.ndarray, margin: float = MARGIN) -> np.ndarray:
    det = FaceDet()
    faces = det.detect(img)
    if not faces:
        raise SystemExit("[FAIL] 画面里没检测到人脸，换一帧再试")
    x, y, w, h, _ = max(faces, key=lambda d: d[2] * d[3])
    mx, my = int(w * margin), int(h * margin)
    x0, y0 = max(0, x - mx // 2), max(0, y - my // 2)
    crop = img[y0:y0 + h + my, x0:x0 + w + mx]
    print(f"人脸 {w}x{h}（短边 {min(w, h)}px）→ 裁出 {crop.shape[1]}x{crop.shape[0]}")
    return crop


def realistic_face(img: np.ndarray, target_px: int) -> np.ndarray:
    """按**真实链路**拿到服务端会看到的那张脸。

    真实顺序是：整窗 → 客户端裁 ROI（脸×1.35）→ 缩到 384 宽 → JPEG q75 →
    服务端在 384 宽的图上再裁一次脸。之前用"原始脸裁好再缩到目标尺寸"来标定，
    量出来的 edge 比真实路径高 15%~20%，阈值因此偏严，干净画面被判成磨皮。
    """
    det = FaceDet()
    faces = det.detect(img)
    if not faces:
        raise SystemExit("[FAIL] 画面里没检测到人脸，换一帧再试")
    x, y, w, h, _ = max(faces, key=lambda d: d[2] * d[3])
    # 让最终服务端看到的脸约等于 target_px：先按比例把整幅图缩放到合适尺寸
    scale = target_px / max(min(w, h), 1)
    scaled = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    sx, sy, sw, sh = [int(round(v * scale)) for v in (x, y, w, h)]
    mx, my = int(sw * MARGIN), int(sh * MARGIN)
    rx, ry = max(0, sx - mx // 2), max(0, sy - my // 2)
    roi = scaled[ry:ry + sh + my, rx:rx + sw + mx]
    if roi.size == 0:
        raise SystemExit("[FAIL] ROI 为空，检查人脸框")
    # 客户端只缩不放：宽度不超过 384 时保持原样
    sent = through_pipeline(roi)
    fx, fy, fw, fh, _ = max(det.detect(sent), key=lambda d: d[2] * d[3])
    mx2, my2 = int(fw * MARGIN), int(fh * MARGIN)
    crop = sent[max(0, fy - my2 // 2): fy + fh + my2 // 2, max(0, fx - mx2 // 2): fx + fw + mx2 // 2]
    return crop


def beauty(img: np.ndarray, c_pct: float) -> np.ndarray:
    r = max(1, int(round(img.shape[0] * c_pct / 100.0)))
    return cv2.bilateralFilter(img, d=2 * r + 1, sigmaColor=40, sigmaSpace=r * 2)


def gauss(img: np.ndarray) -> np.ndarray:
    return cv2.GaussianBlur(img, (5, 5), 1.8)


def through_pipeline(img: np.ndarray, width: int = 384, quality: int = 75) -> np.ndarray:
    """和真实链路一致：先缩到 384 宽（不够宽就不缩），再过 JPEG。"""
    h, w = img.shape[:2]
    if w > width:
        img = cv2.resize(img, (width, int(round(h * width / w))), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    return cv2.imdecode(buf, cv2.IMREAD_COLOR)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default="out/meeting_now.png", help="真实会议截图（默认 out/meeting_now.png）")
    ap.add_argument("--out", default="out/degradation_real_calib.png")
    args = ap.parse_args()

    src = ROOT / args.src
    if not src.exists():
        print(f"[FAIL] 素材缺失：{src}（先跑 tools\\snap_window.py --hwnd <会议窗> --save out\\meeting_now.png）")
        return 2

    base = face_crop(imread(src))
    raw = imread(src)

    table: dict[int, dict[str, float]] = {}
    print(f"\n{'短边':>5} {'变体':<8} {'edge':>7} {'hf':>7} {'mid':>7}")
    for side in SIZES:
        # 按真实链路取脸；磨皮作用在原始画面上（对方的滤镜就是在源头生效的）
        variants = {
            "clear": raw,
            "beauty3": beauty(raw, 3.0 * 100.0 / max(min(face_crop(raw).shape[:2]), 1)),
            "beauty5": beauty(raw, 5.0 * 100.0 / max(min(face_crop(raw).shape[:2]), 1)),
            "gauss": gauss(raw),
        }
        table[side] = {}
        for name, src_img in variants.items():
            face = realistic_face(src_img, side)
            f = features(face)
            table[side][name] = f["edge_density"]
            print(f"{side:>5} {name:<8} {f['edge_density']:7.4f} {f['hf_ratio']:7.4f} {f['mid_ratio']:7.4f}")

    # 阈值：clear 留 8% 余量算"清晰"；beauty3 留 5% 余量算"轻微"边界线
    print(f"\n{'短边':>5} {'clear':>7} {'b3':>7} {'b5':>7} {'gauss':>7} | {'T_clear':>8} {'T_mild':>8}")
    bands = []
    for side in SIZES:
        row = table[side]
        t_clear = round(row["clear"] * 0.92, 4)
        t_mild = round(row["beauty3"] * 0.95, 4)
        if t_mild >= t_clear:  # 磨皮后反而更"锐"（锐化回补）时，别让两档交叉
            t_mild = round(t_clear * 0.75, 4)
        bands.append((side, t_clear, t_mild))
        print(f"{side:>5} {row['clear']:7.4f} {row['beauty3']:7.4f} {row['beauty5']:7.4f} {row['gauss']:7.4f} "
              f"| {t_clear:8.4f} {t_mild:8.4f}")

    # 4 段：≤128 / ≤192 / ≤288 / >288，取各段中位阈值
    def band_of(lo: int, hi: int | None) -> tuple[float, float]:
        vals = [(c, m) for (s, c, m) in bands if s >= lo and (hi is None or s <= hi)]
        cs = sorted(v[0] for v in vals)
        ms = sorted(v[1] for v in vals)
        mid = len(cs) // 2
        return cs[mid], ms[mid]

    out_bands = []
    for lo, hi in ((96, 128), (129, 192), (193, 288), (289, None)):
        c, m = band_of(lo, hi)
        out_bands.append((hi, c, m))
    print("\n# 建议写入 server/core/degradation.py 的 _SIZE_BANDS：")
    print("_SIZE_BANDS = (")
    for hi, c, m in out_bands:
        print(f"    ({'None' if hi is None else hi}, {c}, {m}),")
    print(")")

    # 存对照图，便于人工核对裁出来的是不是脸
    imwrite(args.out, base)
    print(f"\n裁脸样张：{ROOT / args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
