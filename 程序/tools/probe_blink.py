"""眨眼检测探针：只在眼区上量"眼睛闭上时竖边冲量塌下去"这件事。

为什么用眼区的竖边（Sobel y）能量：
- 睁眼时上睫毛/下眼睑/虹膜边缘提供大量竖直梯度；
- 闭眼时这些边界被眼睑抹平，`mean(|Gy|)` 会明显掉下去；
- 它只依赖灰度，不需要关键点，也不受肤色/光照的线性变化影响（比值而非绝对值）。

为什么要 3 帧时间中值：翻拍屏幕有摩尔纹，逐帧强度会跳；中值把这种单帧尖峰压掉。

用法：
    python tools/probe_blink.py --clip ..\\鉴真基线测试\\视频\\L0\\L0-real--01_office-p01.mp4
    python tools/probe_blink.py --grade L0          # 跑整个档位，输出每人统计
"""
from __future__ import annotations

import argparse
import statistics as st
import sys
from collections import deque
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from client.facedet import FaceDet  # noqa: E402

BASE = ROOT.parent / "鉴真基线测试" / "视频"
FPS = 12.0

# 眼区在"人脸框"里的比例：横跨 0.30~0.70（两眼之间到外眼角），纵向 0.30~0.55。
# 这个范围是从 106 点关键点的统计里折中的——没有关键点时够用，且避开口鼻的高梯度区。
EYE_X0, EYE_X1 = 0.22, 0.78
EYE_Y0, EYE_Y1 = 0.30, 0.56


def eye_energy(gray: np.ndarray, box: tuple[int, int, int, int]) -> float:
    x, y, w, h = box
    x0 = int(x + w * EYE_X0)
    x1 = int(x + w * EYE_X1)
    y0 = int(y + h * EYE_Y0)
    y1 = int(y + h * EYE_Y1)
    if x1 - x0 < 6 or y1 - y0 < 4:
        return float("nan")
    roi = gray[y0:y1, x0:x1]
    roi = cv2.GaussianBlur(roi, (0, 0), 1.5)
    gy = cv2.Sobel(roi, cv2.CV_32F, 0, 1, ksize=3)
    return float(np.mean(np.abs(gy)))


def median3(seq: list[float]) -> list[float]:
    out = []
    for i in range(len(seq)):
        win = [v for v in seq[max(0, i - 1):i + 2] if v == v]
        out.append(st.median(win) if win else float("nan"))
    return out


def detect_blinks(series: list[float], fps: float = FPS,
                  drop: float = 0.30, recover: float = 0.90,
                  base_win_s: float = 1.0, max_close_s: float = 0.45) -> list[int]:
    """返回闭眼事件的帧号。闭眼=能量相对基线跌破 (1-drop)，且随后 max_close_s 内回到 recover。"""
    n = len(series)
    bw = max(3, int(base_win_s * fps))
    events: list[int] = []
    i = 0
    while i < n:
        prev = series[max(0, i - bw):i]
        prev = [v for v in prev if v == v]
        if len(prev) < max(3, bw // 2):
            i += 1
            continue
        base = st.median(prev)
        cur = series[i]
        if cur != cur or base <= 1e-6:
            i += 1
            continue
        if cur <= base * (1.0 - drop):
            # 找回升
            span = int(max_close_s * fps)
            back = None
            for j in range(i + 1, min(n, i + span + 1)):
                if series[j] == series[j] and series[j] >= base * recover:
                    back = j
                    break
            if back is not None:
                events.append(i)
                i = back + 1
                continue
        i += 1
    return events


def analyze_clip(path: Path, det: FaceDet, fps: float = FPS) -> dict:
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        return {"clip": path.name, "error": "打不开"}
    raw: list[float | None] = []
    face_px: list[int] = []
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        faces = det.detect(frame)
        if not faces:
            raw.append(None)
            continue
        x, y, w, h = max(faces, key=lambda f: f[2] * f[3])[:4]
        face_px.append(min(w, h))
        raw.append(eye_energy(gray, (x, y, w, h)))
    cap.release()

    series = [v if v is not None else float("nan") for v in raw]
    sm = median3(series)
    events = detect_blinks(sm, fps)
    n = len([v for v in series if v == v])
    dur = len(series) / fps if fps else 0
    return {
        "clip": path.name,
        "frames": len(series),
        "scored": n,
        "seconds": round(dur, 1),
        "face_px": int(st.median(face_px)) if face_px else 0,
        "blinks": len(events),
        "blinks_per_10s": round(len(events) / dur * 10, 2) if dur else 0.0,
        "e_median": round(float(np.nanmedian(sm)), 3) if n else 0.0,
        "e_p10": round(float(np.nanpercentile(sm, 10)), 3) if n else 0.0,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--clip", help="单个 mp4")
    ap.add_argument("--grade", help="跑整个档位目录（L0 / R0 …）")
    ap.add_argument("--fps", type=float, default=FPS)
    ap.add_argument("--drop", type=float, default=0.30)
    args = ap.parse_args()

    det = FaceDet()
    if args.clip:
        clips = [Path(args.clip)]
    elif args.grade:
        root = BASE / args.grade
        clips = sorted(root.rglob("*.mp4"))
    else:
        ap.error("要么 --clip 要么 --grade")
    if not clips:
        print("[FAIL] 没找到视频")
        return 2

    print(f"{'样本':<34}{'帧':>6}{'秒':>7}{'脸px':>6}{'眨眼':>5}{'次/10s':>8}{'E中位':>8}{'E_p10':>8}")
    for c in clips:
        r = analyze_clip(c, det, args.fps)
        if "error" in r:
            print(f"{c.name:<34}  {r['error']}")
            continue
        print(f"{r['clip'][:33]:<34}{r['frames']:>6}{r['seconds']:>7.1f}{r['face_px']:>6}"
              f"{r['blinks']:>5}{r['blinks_per_10s']:>8.2f}{r['e_median']:>8.3f}{r['e_p10']:>8.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
