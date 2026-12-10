"""对"同一张脸"试几种预处理，看 GenD 的分数会不会跟着变。

动机（2026-12-01）：真人被报到 0.88~0.91，画面同时被判"重度平滑"
（edge_density 0.041 vs 阈值 0.0645）。要么这张脸本身贴近合成簇，
要么是"糊/低对比"把模型带偏了。我们只能改自己这一半，所以先量清楚——
同一批帧换四种预处理，分数怎么动：

    native  原样（对照组，就是线上现在送的）
    sharp   轻度 USM（radius 1.2, amount 0.8）
    clahe   局部对比度拉伸（clip 2.0, tile 8）
    updown  先放大 2 倍再缩回（模拟"更软"，看方向是否单调）

判读：
- sharp / clahe 明显降分 → 是模糊/低对比把模型带偏，可考虑上传前轻增强；
- 四者几乎不动       → 这张脸本身在合成簇附近，改预处理没用，只能靠别的证据轴。

两种取样：
    python tools/probe_face_variants.py --video "...\\L0\\L0-real--03_office-p03.mp4"
    python tools/probe_face_variants.py --title Hrgge --n 8
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from server.core import degradation  # noqa: E402
from tools.probe_fake_dist import post, read_key  # noqa: E402

GEN_URL = "http://127.0.0.1:20091/api/v1/detect/cascade"


def _crop(img: np.ndarray, box) -> np.ndarray:
    x, y, w, h = (int(v) for v in box)
    H, W = img.shape[:2]
    x, y = max(0, min(x, W - 1)), max(0, min(y, H - 1))
    w, h = min(w, W - x), min(h, H - y)
    return img[y:y + h, x:x + w]


def _patch_from_face(img: np.ndarray, fx: int, fy: int, fw: int, fh: int) -> np.ndarray:
    pad = int(max(fw, fh) * 0.22)
    return _crop(img, (fx - pad, fy - pad, fw + 2 * pad, fh + 2 * pad))


def v_native(p: np.ndarray) -> np.ndarray:
    return p


def v_sharp(p: np.ndarray) -> np.ndarray:
    blur = cv2.GaussianBlur(p, (0, 0), 1.2)
    return cv2.addWeighted(p, 1.8, blur, -0.8, 0)


def v_clahe(p: np.ndarray) -> np.ndarray:
    lab = cv2.cvtColor(p, cv2.COLOR_BGR2LAB)
    l, a, b = cv2.split(lab)
    l = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(l)
    return cv2.cvtColor(cv2.merge([l, a, b]), cv2.COLOR_LAB2BGR)


def v_updown(p: np.ndarray) -> np.ndarray:
    h, w = p.shape[:2]
    up = cv2.resize(p, (w * 2, h * 2), interpolation=cv2.INTER_CUBIC)
    return cv2.resize(up, (w, h), interpolation=cv2.INTER_AREA)


VARIANTS = {"native": v_native, "sharp": v_sharp, "clahe": v_clahe, "updown": v_updown}


def p75_of(frames: list[np.ndarray], key: str) -> tuple[float, bool]:
    resp = post(GEN_URL, key, frames)
    stages = (resp.get("data") or {}).get("stages") or {}
    scores: list[float] = []
    for name in ("heavy", "light"):
        for v in (stages.get(name) or {}).get("per_frame") or []:
            try:
                scores.append(float(v))
            except (TypeError, ValueError):
                pass
    heavy = bool((stages.get("heavy") or {}).get("per_frame"))
    if not scores:
        return float("nan"), heavy
    scores.sort()
    return scores[min(len(scores) - 1, int(len(scores) * 0.75))], heavy


def from_video(path: str, n: int) -> tuple[list[np.ndarray], int]:
    from client.facedet import FaceDet

    cap = cv2.VideoCapture(str(Path(path)))
    if not cap.isOpened():
        print(f"打不开 {path}")
        return [], 0
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0) or 300
    det = FaceDet()
    patches: list[np.ndarray] = []
    face_px = 0
    for i in range(n):
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(total * (i + 0.5) / n))
        ok, frame = cap.read()
        if not ok:
            continue
        faces = det.detect(frame)
        if not faces:
            continue
        fx, fy, fw, fh, _ = max(faces, key=lambda f: f[2] * f[3])
        p = _patch_from_face(frame, fx, fy, fw, fh)
        if p.size:
            patches.append(p)
            face_px = int(min(fw, fh))
    cap.release()
    return patches, face_px


def from_window(title: str, n: int, interval: float) -> tuple[list[np.ndarray], int]:
    from client.roi import MeetingRoiFinder
    from tools.grab_window import enum_windows, grab

    hwnd = 0
    for w in enum_windows():
        if title and title in (w.title or ""):
            hwnd = w.hwnd
            break
    if not hwnd:
        print(f"未找到窗口 {title!r}")
        return [], 0
    print(f"目标窗口 hwnd={hwnd}")
    finder = MeetingRoiFinder()
    patches: list[np.ndarray] = []
    face_px = 0
    for i in range(n):
        frame = grab(hwnd)
        if frame is None or frame.size == 0:
            print(f"[{i}] 抓不到窗口")
            continue
        box = finder.update(frame)
        if box is None or not box.face_box:
            print(f"[{i}] 没定位到人像区/人脸")
            time.sleep(interval)
            continue
        roi = _crop(frame, box.as_tuple())
        fx, fy, fw, fh = box.face_box
        p = _patch_from_face(roi, int(fx - box.x), int(fy - box.y), int(fw), int(fh))
        if p.size:
            patches.append(p)
            face_px = int(min(fw, fh))
        time.sleep(interval)
    return patches, face_px


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", default="")
    ap.add_argument("--title", default="Hrgge")
    ap.add_argument("--n", type=int, default=8)
    ap.add_argument("--interval", type=float, default=0.35)
    args = ap.parse_args()

    key = read_key()
    if args.video:
        patches, face_px = from_video(args.video, args.n)
        label = Path(args.video).name
    else:
        patches, face_px = from_window(args.title, args.n, args.interval)
        label = f"窗口 {args.title}"
    if not patches:
        print("没采到补丁（画面里没有可用人脸？）")
        return 1

    edges = sorted(float(degradation.estimate(p, face_px)["edge_density"]) for p in patches)
    print(f"{label} | 采到 {len(patches)} 帧 | 人脸 {face_px}px | "
          f"补丁 {patches[0].shape[1]}x{patches[0].shape[0]} | edge 中位 {edges[len(edges)//2]:.4f}")

    print(f"\n{'variant':8} {'p75':>7} {'heavy':>6}")
    base = None
    for name, fn in VARIANTS.items():
        frames = [fn(p) for p in patches]
        s, heavy = p75_of(frames, key)
        if base is None:
            base = s
        delta = "" if s != s else f"   ({s - base:+.3f})"
        print(f"{name:8} {s:7.3f} {str(heavy):>6}{delta}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
