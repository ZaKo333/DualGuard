# -*- coding: utf-8 -*-
"""对照实验：同一张人脸的"手机拍屏（经会议）"vs"数字原图"，看哪个量能分开。

上一次失败的教训：把"真人直拍"当负样本时，量到的是皮肤纹理，不是屏幕性。
这次换成**受控对照**——同一个人、同一张图，只有"是否被屏幕+相机拍过"这一项不同：

  正样本 out/cmp_meeting.png  腾讯会议里对方手机拍屏传过来的画面
  负样本 out/cmp_browser.png  浏览器里的数字原图

量三个东西（都在人脸补丁上，缩放到同一尺寸）：
  grid   脸颊平坦区的 Laplacian 标准差（屏幕像素栅格会让"平坦皮肤"也不平）
  ratio  grid ÷ 眼/唇边缘区的 Laplacian 标准差（用边缘做归一化，抵消清晰度差异）
  hfr    平坦区高频能量占比（>0.25 奈奎斯特）
"""
from __future__ import annotations

import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from client.facedet import FaceDet  # noqa: E402
from shared.imgio import imread  # noqa: E402

SIZE = 256


def face_patch(img: np.ndarray, det: FaceDet, pad: float = 0.22, size: int | None = None):
    """`size=None` 时返回**原始分辨率**的裁剪——摩尔纹的周期只有 2~4px，
    缩放会把它抹掉（这是前一轮全部判据失败的真正原因）。"""
    got = det.detect(img)
    if not got:
        return None
    x, y, w, h = max(got, key=lambda b: b[2] * b[3])[:4]
    p = int(max(w, h) * pad)
    H, W = img.shape[:2]
    x0, y0 = max(0, x - p), max(0, y - p)
    x1, y1 = min(W, x + w + p), min(H, y + h + p)
    crop = img[y0:y1, x0:x1]
    if size:
        crop = cv2.resize(crop, (size, size), interpolation=cv2.INTER_AREA)
    return crop


def zones(patch: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """返回（平坦区：两颊下半，边缘区：眼+唇带）。人脸框内归一化坐标。"""
    h, w = patch.shape[:2]
    cheek = np.concatenate([
        patch[int(0.55 * h):int(0.80 * h), int(0.16 * w):int(0.34 * w)],
        patch[int(0.55 * h):int(0.80 * h), int(0.66 * w):int(0.84 * w)],
    ], axis=1)
    # 两块带子高度不同，统一缩到同一高度再拼（直接 concatenate 会因行数不等报错）
    eye = patch[int(0.30 * h):int(0.45 * h), int(0.25 * w):int(0.75 * w)]
    lip = patch[int(0.72 * h):int(0.86 * h), int(0.35 * w):int(0.65 * w)]
    hh = min(eye.shape[0], lip.shape[0])
    eye = cv2.resize(eye, (eye.shape[1], hh), interpolation=cv2.INTER_AREA)
    lip = cv2.resize(lip, (lip.shape[1], hh), interpolation=cv2.INTER_AREA)
    edge = np.concatenate([eye, lip], axis=1)
    return cheek, edge


def stats(patch: np.ndarray) -> dict:
    g = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
    cheek, edge = zones(g)
    lc = float(cv2.Laplacian(cheek, cv2.CV_32F).std())
    le = float(cv2.Laplacian(edge, cv2.CV_32F).std())
    # 高频能量占比
    win = cv2.createHanningWindow(cheek.shape[::-1], cv2.CV_32F)
    mag = np.abs(np.fft.fftshift(np.fft.fft2(cheek * win)))
    yy, xx = np.mgrid[0:cheek.shape[0], 0:cheek.shape[1]]
    r = np.hypot(xx - cheek.shape[1] / 2, yy - cheek.shape[0] / 2)
    rmax = min(cheek.shape) / 2
    hf = float(mag[r > 0.25 * rmax].mean() / max(mag.mean(), 1e-9))
    return {"grid": round(lc, 3), "edge": round(le, 3),
            "ratio": round(lc / le, 4) if le > 1e-6 else 0.0, "hfr": round(hf, 4)}


def periodicity(cheek: np.ndarray) -> dict:
    """平坦区高通后的自相关：屏幕栅格会留下"某个固定间距"的周期峰。

    返回 lag（周期像素）、peak（该峰的归一化强度）、flag（是否像栅格）。
    人脸的平坦皮肤没有固定周期；屏幕像素栅格/摩尔纹有。
    """
    g = cv2.cvtColor(cheek, cv2.COLOR_BGR2GRAY).astype(np.float32)
    g = g - cv2.GaussianBlur(g, (0, 0), 2.0)          # 去掉低频明暗
    g = g * cv2.createHanningWindow(g.shape[::-1], cv2.CV_32F)
    f = np.fft.fft2(g, (256, 256))
    ac = np.real(np.fft.ifft2(f * np.conj(f)))
    ac = np.fft.fftshift(ac)
    ac /= max(ac.max(), 1e-9)
    cy, cx = np.array(ac.shape) // 2
    best_lag, best_val = 0, 0.0
    for lag in range(2, 9):                            # 2~8 px 的周期
        vals = [ac[cy + dy * lag, cx + dx * lag]
                for dy, dx in ((0, 1), (1, 0), (1, 1), (1, -1))]
        v = float(np.mean(vals))
        if v > best_val:
            best_lag, best_val = lag, v
    return {"lag": best_lag, "peak": round(best_val, 4), "flag": best_val >= 0.35}


def main() -> int:
    det = FaceDet()
    for tag, name in [("拍屏（会议）", "cmp_meeting.png"), ("数字原图（浏览器）", "cmp_browser.png")]:
        img = imread(ROOT / "out" / name)
        if img is None:
            print(f"{tag}: 读不到 {name}")
            continue
        for label, size in (("原生分辨率", None), ("缩到256", SIZE)):
            patch = face_patch(img, det, size=size)
            if patch is None:
                print(f"{tag}[{label}]: 没检出人脸")
                continue
            s = stats(patch)
            cheek, _ = zones(cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY))
            p = periodicity(cv2.cvtColor(cheek, cv2.COLOR_GRAY2BGR))
            print(f"{tag:<16}{label:<8} 补丁{patch.shape[1]}x{patch.shape[0]} "
                  f"grid={s['grid']:6.2f} ratio={s['ratio']:.4f} hfr={s['hfr']:.4f} "
                  f"lag={p['lag']}px peak={p['peak']:.3f} 栅格={'是' if p['flag'] else '否'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
