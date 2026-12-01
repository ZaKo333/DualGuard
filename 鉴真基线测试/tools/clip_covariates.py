# -*- coding: utf-8 -*-
"""算每条样本的协变量：运动能量、偏航代理、脸高、嘴部运动、响度。

为什么要这几个：服务端侧发现"大脸低分"的 4 条，怀疑是段内静止 / 侧脸 / 半张脸 /
换的脸与原脸太像。没有协变量就分不清"模型缺陷"与"样本缺陷"。

- `motion_energy`：人脸框内帧差中位数（0-255 灰度差），静止段会掉到 <2。
- `yaw_proxy`：YuNet 5 点里鼻尖相对两眼中点的水平偏移 ÷ 瞳距。正视 ≈ 0，
  侧脸会明显偏向一侧；只是代理量，不是真实角度。
- `yaw_spread`：上面那个量在整条里的标准差，衡量"这段有没有转头"。
- `face_px`：人脸框宽高中位数。
- `mouth_motion`：人脸下半区（0.58 以下）帧差中位数。
- `mean_db`：音频均值电平（ffmpeg volumedetect），顺便查有没有静音段。

用法：
  python clip_covariates.py a.mp4 b.mp4 --group FR
  python clip_covariates.py --names-file 结果\\验收\\_low4.txt --out 结果\\验收\\cov.csv
"""
from __future__ import annotations

import argparse
import csv
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

import cv2
import numpy as np

WS = pathlib.Path(__file__).resolve().parents[2]
INBOX = WS / "鉴真基线测试" / "视频" / "AI视频" / "AI视频" / "inbox"
OUT_DIR = WS / "鉴真基线测试" / "结果" / "验收"
MODEL = WS / "素材与源码" / "models" / "yunet.onnx"
FFMPEG = r"C:\Program Files\Topaz Labs LLC\Topaz Video AI\ffmpeg.exe"
DET_W = 640


def yunet() -> str:
    """中文路径下 FaceDetectorYN_create 会静默失败，先复制到纯 ASCII 临时路径"""
    dst = pathlib.Path(tempfile.gettempdir()) / "cov_yunet.onnx"
    if not dst.exists():
        shutil.copyfile(MODEL, dst)
    return str(dst)


def probe_audio_db(path: pathlib.Path) -> str:
    if not pathlib.Path(FFMPEG).exists():
        return ""
    try:
        p = subprocess.run(
            [FFMPEG, "-hide_banner", "-nostats", "-i", str(path), "-af", "volumedetect",
             "-f", "null", "NUL"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        )
        m = re.search(r"mean_volume:\s*(-?[\d.]+) dB", p.stderr or "")
        return f"{float(m.group(1)):.1f}" if m else ""
    except Exception:                                      # noqa: BLE001
        return ""


def analyse(path: pathlib.Path, step: int = 1) -> dict:
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        return {"status": "decode_fail"}
    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 0)
    scale = DET_W / w if w > DET_W else 1.0
    det = cv2.FaceDetectorYN.create(yunet(), "", (int(w * scale), int(h * scale)), 0.6, 0.3, 5000)
    fpx, motion, mouth, yaw, dets, total = [], [], [], [], 0, 0
    prev = None
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        total += 1
        if total % step:
            continue
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        img = cv2.resize(frame, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) \
            if scale != 1.0 else frame
        _, faces = det.detect(img)
        if faces is not None and len(faces):
            f = faces[np.argmax(faces[:, 2] * faces[:, 3])]
            x, y, bw, bh = (f[:4] / scale).tolist()
            dets += 1
            fpx.append(max(bw, bh))
            # 5 点：右眼、左眼、鼻尖、右嘴角、左嘴角
            pts = (f[4:14] / scale).reshape(5, 2)
            eye_mid = (pts[0] + pts[1]) / 2
            iod = float(np.linalg.norm(pts[0] - pts[1]))
            if iod > 4:
                yaw.append(float((pts[2][0] - eye_mid[0]) / iod))
            if prev is not None:
                x0, y0 = int(max(0, x)), int(max(0, y))
                x1, y1 = int(min(w, x + bw)), int(min(h, y + bh))
                if x1 - x0 > 8 and y1 - y0 > 8:
                    cur = gray[y0:y1, x0:x1].astype(np.int16)
                    pre = prev[y0:y1, x0:x1].astype(np.int16)
                    motion.append(float(np.mean(np.abs(cur - pre))))
                    my0 = int(y0 + (y1 - y0) * 0.58)
                    cm, pm = gray[my0:y1, x0:x1], prev[my0:y1, x0:x1]
                    if cm.size:
                        mouth.append(float(np.mean(np.abs(cm.astype(np.int16) - pm.astype(np.int16)))))
            prev = gray
        else:
            prev = gray
    cap.release()

    def med(a):
        return round(float(np.median(a)), 3) if a else ""

    return {
        "status": "ok",
        "frames": total,
        "fps": round(fps, 3),
        "detect_ratio": round(dets / max(1, len(range(0, total, step))), 3),
        "face_px": med(fpx),
        "motion_energy": med(motion),
        "mouth_motion": med(mouth),
        "yaw_proxy": med(yaw),
        "yaw_spread": round(float(np.std(yaw)), 3) if len(yaw) > 1 else "",
        "mean_db": probe_audio_db(path),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="*")
    ap.add_argument("--group", default="FR")
    ap.add_argument("--names-file", default="")
    ap.add_argument("--out", default=str(OUT_DIR / "cov.csv"))
    ap.add_argument("--step", type=int, default=1)
    args = ap.parse_args()

    names = list(args.files)
    if args.names_file:
        names += [ln.strip() for ln in
                  open(args.names_file, encoding="utf-8").read().split("\n") if ln.strip()]
    paths = []
    for n in names:
        p = pathlib.Path(n)
        if p.exists():
            paths.append(p)
        else:
            hits = list(INBOX.glob(f"*/{n}"))
            if hits:
                paths.append(hits[0])
    if not paths:
        print("没有可处理的文件")
        return 2

    rows = []
    for p in paths:
        rec = {"file": p.name, "group": p.parent.name, **analyse(p, args.step)}
        rows.append(rec)
        print(f"{p.name:42s} {rec['status']:12s} face={rec['face_px']!s:>6s} "
              f"motion={rec['motion_energy']!s:>6s} mouth={rec['mouth_motion']!s:>6s} "
              f"yaw={rec['yaw_proxy']!s:>7s} spread={rec['yaw_spread']!s:>6s} "
              f"det={rec['detect_ratio']} dB={rec['mean_db']}", flush=True)

    cols = ["file", "group", "status", "frames", "fps", "detect_ratio", "face_px",
            "motion_energy", "mouth_motion", "yaw_proxy", "yaw_spread", "mean_db"]
    with open(args.out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    print(f"\n写入 {args.out}：{len(rows)} 行")
    return 0


if __name__ == "__main__":
    sys.exit(main())
