# -*- coding: utf-8 -*-
"""从 7 条 L0 真人视频里抽 300 帧人脸，做"生成 vs 真人"的对照侧。

口径与基线侧一致：YuNet 取最大框，以 1.12 倍边长裁正方形（含少量背景，
避免把检测框边缘的插值痕迹当成线索），落 512 与 224 两版。

中文路径的坑：cv2.imread 会静默失败，统一 np.fromfile + imdecode；
YuNet 模型路径含中文会静默降级成 Haar，先复制到 %TEMP% 再加载。

用法：
  python sample_real_faces.py            # 全量 300 帧
  python sample_real_faces.py --limit 30 # 试跑
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import pathlib
import shutil
import sys
import tempfile

import cv2
import numpy as np

WS = pathlib.Path(__file__).resolve().parents[2]
SRC = WS / "鉴真基线测试" / "视频" / "v2" / "L0"
OUT = WS / "_对话与产物" / "模型" / "real300"
YUNET = WS / "素材与源码" / "models" / "yunet.onnx"
DET_W = 640
CROP_MUL = 1.12


def yunet_path() -> str:
    dst = pathlib.Path(tempfile.gettempdir()) / "real300_yunet.onnx"
    if not dst.exists():
        shutil.copyfile(YUNET, dst)
    return str(dst)


def sha256(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def crop_face(frame: np.ndarray, face: np.ndarray) -> tuple[np.ndarray, float]:
    h, w = frame.shape[:2]
    x, y, bw, bh = face[:4].astype(float)
    side = max(bw, bh) * CROP_MUL
    cx, cy = x + bw / 2, y + bh / 2
    x0, y0 = int(round(cx - side / 2)), int(round(cy - side / 2))
    x1, y1 = x0 + int(round(side)), y0 + int(round(side))
    # 越界时整体平移而不是缩小，保持 1:1 边长
    if x0 < 0:
        x1 -= x0
        x0 = 0
    if y0 < 0:
        y1 -= y0
        y0 = 0
    x1, y1 = min(x1, w), min(y1, h)
    patch = frame[y0:y1, x0:x1]
    return patch, float(min(bw, bh))


def write_img(path: pathlib.Path, img: np.ndarray) -> None:
    """cv2.imwrite 在中文路径下静默失败，走 imencode + tofile"""
    ok, buf = cv2.imencode(".png", img)
    if not ok:
        raise RuntimeError(f"编码失败 {path.name}")
    buf.tofile(str(path))


def resample(patch: np.ndarray, size: int) -> np.ndarray:
    interp = cv2.INTER_AREA if patch.shape[0] > size else cv2.INTER_CUBIC
    return cv2.resize(patch, (size, size), interpolation=interp)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--total", type=int, default=300)
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    clips = sorted(SRC.glob("*.mp4"))
    if not clips:
        print(f"没找到视频：{SRC}")
        return 2

    per = [args.total // len(clips) + (1 if i < args.total % len(clips) else 0)
           for i in range(len(clips))]
    if args.limit:
        # 试跑：按比例削，保证每条都有样本
        per = [max(1, round(p * args.limit / args.total)) for p in per]

    (OUT / "512").mkdir(parents=True, exist_ok=True)
    (OUT / "224").mkdir(parents=True, exist_ok=True)

    det_path = yunet_path()
    rows = []
    for clip, want in zip(clips, per):
        cap = cv2.VideoCapture(str(clip))
        if not cap.isOpened():
            print(f"{clip.name}: 打不开")
            continue
        n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 12.0)
        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        scale = DET_W / w if w > DET_W else 1.0
        det = cv2.FaceDetectorYN.create(det_path, "", (int(w * scale), int(h * scale)),
                                        0.6, 0.3, 100)
        if n <= 0:
            n = 100000
        targets = np.linspace(0, max(0, n - 2), want).astype(int)
        got = 0
        for idx in targets:
            if got >= want:
                break
            for probe in range(idx, min(n, idx + 40)):
                cap.set(cv2.CAP_PROP_POS_FRAMES, int(probe))
                ok, frame = cap.read()
                if not ok:
                    break
                img = (cv2.resize(frame, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
                       if scale != 1.0 else frame)
                _, faces = det.detect(img)
                if faces is None or not len(faces):
                    continue
                face = faces[np.argmax(faces[:, 2] * faces[:, 3])] / scale
                patch, face_px = crop_face(frame, face)
                if patch.shape[0] < 64 or patch.shape[1] < 64:
                    continue
                tag = clip.stem.split("--")[-1].split("_")[0]
                name = f"r{len(rows) + 1:03d}_{tag}.png"
                p512 = OUT / "512" / name
                write_img(p512, resample(patch, 512))
                write_img(OUT / "224" / name, resample(patch, 224))
                rows.append({
                    "file": name, "clip": clip.name, "frame_idx": int(probe),
                    "t": round(probe / fps, 3), "face_px": round(face_px, 1),
                    "sha256": sha256(p512),
                })
                got += 1
                break
        cap.release()
        print(f"{clip.name}: {got}/{want}  face_px 中位 "
              f"{np.median([r['face_px'] for r in rows if r['clip'] == clip.name]) if got else 0:.0f}")

    man = OUT / "real_manifest.csv"
    with open(man, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["file", "clip", "frame_idx", "t", "face_px", "sha256"])
        w.writeheader()
        w.writerows(rows)
    print(f"\n共 {len(rows)} 帧 → {OUT}\nmanifest → {man}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
