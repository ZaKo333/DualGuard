# -*- coding: utf-8 -*-
"""导出"大脸低分"那 4 条的帧，供人工判断是侧脸/静止还是模型盲区。

产出：`鉴真基线测试\帧导出\低分4条\<clip>_f<N>.jpg`（整帧 + 人脸框）与
     同名 `_patch<N>.jpg`（实际送模型的补丁，人脸 + 22% 边距、原生分辨率）。
"""

from __future__ import annotations

import sys
from pathlib import Path

import cv2

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from client.facedet import FaceDet  # noqa: E402
from shared.imgio import imwrite  # noqa: E402  # cv2.imwrite 在中文路径静默失败

BASE = ROOT.parent / "鉴真基线测试"
FAKE = BASE / "视频" / "AI视频"
OUT = BASE / "帧导出" / "低分4条"

TARGETS = [
    ("A_p01_to_p06.mp4", 0.291),
    ("AHD_p03_to_p04.mp4", 0.314),
    ("F_p01_on_p04_voicep02_seg2.mp4", 0.372),
    ("FF_p02_on_p04_voicep02_seg2.mp4", 0.464),
]
PAD = 0.22


def find(name: str) -> Path | None:
    for p in FAKE.rglob(name):
        return p
    return None


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    det = FaceDet()
    for name, score in TARGETS:
        src = find(name)
        if src is None:
            print(f"[skip] 找不到 {name}")
            continue
        cap = cv2.VideoCapture(str(src))
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        stem = src.stem
        picked = 0
        for k in range(6):
            idx = int(total * k / 6) if total else k
            cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
            ok, img = cap.read()
            if not ok:
                continue
            faces = det.detect(img)
            vis = img.copy()
            tag = "no-face"
            if faces:
                big = max(faces, key=lambda b: b[2] * b[3])
                x, y, w, h = (int(v) for v in big[:4])
                cv2.rectangle(vis, (x, y), (x + w, y + h), (0, 0, 255), 2)
                tag = f"face{min(w, h)}px"
                pad = int(round(max(w, h) * PAD))
                x0, y0 = max(0, x - pad), max(0, y - pad)
                x1, y1 = min(img.shape[1], x + w + pad), min(img.shape[0], y + h + pad)
                imwrite(OUT / f"{stem}_patch{k}.jpg", img[y0:y1, x0:x1], quality=90)
            cv2.putText(vis, f"{tag} p75={score:.3f}", (8, 28),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 255, 0), 2)
            imwrite(OUT / f"{stem}_f{k}.jpg", vis, quality=88)
            picked += 1
        cap.release()
        print(f"[ok] {name}: 导出 {picked} 帧")
    print(f"\n输出目录：{OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
