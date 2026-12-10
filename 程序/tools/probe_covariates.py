# -*- coding: utf-8 -*-
"""低分漏检样本的协变量：把"为什么这 4 条大脸却只给 0.16~0.31"变成可比的数。

给隔壁做协变量分析用的三组对照：
  miss          4 条实测漏检（A_p01_to_p06 / AHD_p03_to_p04 / F_p01_on_p04_seg2 / FF_p02_on_p04_seg2）
  control_fake  同样 4 个工具里分数高的（每工具 2 条）
  real          L0 真人 7 条

每条算这些量（都在"人脸 + 22% 边距"的补丁上，和线上口径一致）：

  face_px        人脸框短边中位数（分辨率天花板）
  yaw_deg        鼻尖相对两眼中点的水平偏移 / 眼距 × 45（粗估，但组间可比）
  pitch_deg      鼻尖相对眼中点-口中点连线的垂直偏移 / 脸高 × 45
  roll_deg       两眼连线与水平夹角
  motion_energy  相邻帧灰度差均值（64×64，归一化 0~1）——人动得越厉害越大
  sharpness      补丁 Laplacian 方差（清晰度，直接受压缩影响）
  brightness     补丁灰度均值
  kbps           文件码率（size×8÷时长）

用法：
  python tools\\probe_covariates.py --out ..\\鉴真基线测试\\结果\\低分漏检协变量.csv
"""

from __future__ import annotations

import argparse
import csv
import math
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from client.facedet import ascii_model_path, model_path   # noqa: E402
from probe_fake_dist import face_patch, per_frame, post, read_key  # noqa: E402

BASE = ROOT.parent / "鉴真基线测试"
FAKE_DIR = BASE / "视频" / "AI视频"
REAL_DIR = BASE / "视频" / "L0"
URL = "http://127.0.0.1:20091/api/v1/detect/cascade"
PAD = 0.22
MAX_FRAMES = 24          # 每条取这么多帧（够算中位数，又不至于跑一晚上）

MISS = [
    "A_p01_to_p06.mp4",
    "AHD_p03_to_p04.mp4",
    "F_p01_on_p04_voicep02_seg2.mp4",
    "FF_p02_on_p04_voicep02_seg2.mp4",
]
CONTROL_TOOLS = ["A_换脸", "AHD", "F_换脸换声", "FF_换脸换声"]


def make_det(score_thr: float = 0.5):
    p = model_path()
    if p is None:
        raise SystemExit("[FAIL] 找不到 models/yunet.onnx")
    d = cv2.FaceDetectorYN.create(str(ascii_model_path(p)), "", (320, 320), score_thr, 0.3, 50)
    return d


def detect_landmarks(det, img):
    h, w = img.shape[:2]
    det.setInputSize((w, h))
    _n, faces = det.detect(img)
    if faces is None or len(faces) == 0:
        return None
    f = max(faces, key=lambda r: float(r[2]) * float(r[3]))
    return [float(v) for v in f]


def pose_from(f) -> dict:
    ex1, ey1, ex2, ey2 = f[4], f[5], f[6], f[7]
    nx, ny = f[8], f[9]
    m1x, m1y, m2x, m2y = f[10], f[11], f[12], f[13]
    eye_mid = ((ex1 + ex2) / 2.0, (ey1 + ey2) / 2.0)
    mouth_mid = ((m1x + m2x) / 2.0, (m1y + m2y) / 2.0)
    eye_dist = max(1e-3, math.hypot(ex2 - ex1, ey2 - ey1))
    face_h = max(1e-3, math.hypot(mouth_mid[0] - eye_mid[0], mouth_mid[1] - eye_mid[1]) * 1.6)
    yaw = (nx - eye_mid[0]) / eye_dist * 45.0
    mid_y = (eye_mid[1] + mouth_mid[1]) / 2.0
    pitch = (ny - mid_y) / face_h * 45.0
    roll = math.degrees(math.atan2(ey2 - ey1, ex2 - ex1))
    return {"yaw_deg": yaw, "pitch_deg": pitch, "roll_deg": roll}


def clip_stats(path: Path, det, key: str) -> dict | None:
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        return None
    fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    frame_count = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0
    # 时长必须用"总帧数 ÷ fps"：下面为了省时间只读到 24 个补丁就 break，
    # 用已读帧数算时长会把码率放大好几倍（第一版就是这么错的）。
    dur = (frame_count / fps) if (frame_count > 0 and fps) else 0.0
    step = max(1, int(round(fps / 4.0)))       # 4fps 采样，够算 motion，不拖时间
    rows, prev_small, patches = [], None, []
    i = 0
    while len(patches) < MAX_FRAMES:
        ok, img = cap.read()
        if not ok:
            break
        if i % step == 0:
            f = detect_landmarks(det, img)
            if f:
                box = (f[0], f[1], f[2], f[3])
                patch = face_patch(img, box)
                if patch is not None:
                    gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
                    small = cv2.resize(gray, (64, 64), interpolation=cv2.INTER_AREA).astype(np.float32)
                    me = float(np.mean(np.abs(small - prev_small)) / 255.0) if prev_small is not None else np.nan
                    prev_small = small
                    p = pose_from(f)
                    rows.append({
                        "face_px": min(box[2], box[3]),
                        "motion_energy": me,
                        "sharpness": float(cv2.Laplacian(gray, cv2.CV_64F).var()),
                        "brightness": float(gray.mean()),
                        **p,
                    })
                    patches.append(patch)
        i += 1
    cap.release()
    if not rows:
        return None
    kbps = (path.stat().st_size * 8 / 1000.0 / dur) if dur > 0 else 0.0
    out = {}
    for k in ("face_px", "motion_energy", "sharpness", "brightness", "yaw_deg", "pitch_deg", "roll_deg"):
        vals = [r[k] for r in rows if not (isinstance(r[k], float) and math.isnan(r[k]))]
        out[k] = float(np.median(vals)) if vals else float("nan")
    # 姿态用绝对值的中位数（左右转都算"偏离正脸"）
    for k in ("yaw_deg", "pitch_deg", "roll_deg"):
        vals = [abs(r[k]) for r in rows]
        out[k + "_abs"] = float(np.median(vals))
    out["kbps"] = round(kbps, 1)
    out["frames"] = len(rows)

    try:
        resp = post(URL, key, patches[:8])
        vals = per_frame(resp)
        out["p75"] = round(float(np.percentile(vals, 75)), 4) if vals else float("nan")
    except Exception as e:                                  # noqa: BLE001
        print(f"  [warn] {path.name}: 打分失败 {type(e).__name__}")
        out["p75"] = float("nan")
    return out


def collect() -> list[dict]:
    key = read_key()
    det = make_det()
    rows: list[dict] = []

    def add(path: Path, group: str):
        st = clip_stats(path, det, key)
        if st is None:
            print(f"  [skip] {path.name}: 没检出人脸")
            return
        st.update({"group": group, "file": path.name, "tool": path.parent.name})
        rows.append(st)
        print(f"  {group:<12} {path.name[:36]:<38} face={st['face_px']:>4.0f}px "
              f"p75={st['p75']:.3f} yaw={st['yaw_deg_abs']:.1f} pitch={st['pitch_deg_abs']:.1f} "
              f"motion={st['motion_energy']:.4f}")

    for name in MISS:
        p = next(FAKE_DIR.rglob(name), None)
        if p is None:
            print(f"  [miss] 找不到 {name}")
            continue
        add(p, "miss")
    for tool in CONTROL_TOOLS:
        cand = [p for p in FAKE_DIR.rglob("*.mp4") if p.parent.name == tool and p.name not in MISS]
        for p in sorted(cand)[:2]:
            add(p, "control_fake")
    for p in sorted(REAL_DIR.glob("*.mp4")):
        add(p, "real")
    return rows


def summarize(rows: list[dict]) -> None:
    keys = ["face_px", "yaw_deg_abs", "pitch_deg_abs", "roll_deg_abs",
            "motion_energy", "sharpness", "brightness", "kbps", "p75"]
    print("\n组中位数：")
    head = f"{'group':<14}" + "".join(f"{k:>14}" for k in keys)
    print(head)
    for g in ("miss", "control_fake", "real"):
        sub = [r for r in rows if r["group"] == g]
        if not sub:
            continue
        line = f"{g:<14}"
        for k in keys:
            vals = [r[k] for r in sub if not (isinstance(r[k], float) and math.isnan(r[k]))]
            line += f"{np.median(vals):>14.4g}" if vals else f"{'-':>14}"
        print(line)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(BASE / "结果" / "低分漏检协变量.csv"))
    args = ap.parse_args()
    rows = collect()
    if not rows:
        print("[FAIL] 一条都没算出来")
        return 2
    order = ["group", "file", "tool", "face_px", "yaw_deg", "pitch_deg", "roll_deg",
             "yaw_deg_abs", "pitch_deg_abs", "roll_deg_abs", "motion_energy",
             "sharpness", "brightness", "kbps", "frames", "p75"]
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=order, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    summarize(rows)
    print(f"\n[ok] {len(rows)} 条 → {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
