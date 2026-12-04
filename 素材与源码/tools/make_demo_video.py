"""把入选的 6 张 AI 人脸做成一段"像视频通话"的片子，供演示播放。

为什么不用静态图：现场放静态图，观众第一反应是"这是张照片"，会去质疑"照片也能算生成？"；
放一段有轻微呼吸感、有编码噪声的片子，才像"对面坐着个 AI 人"。

动效只用三样，都是摄像头里真实会出现的，不会引入"假动"的痕迹：
    1. 极缓慢的缩放（1.00 → 1.03，8 秒）—— 手持/坐姿的自然漂移
    2. 逐帧轻微亮度抖动（±1.5 灰阶）—— 自动曝光的呼吸
    3. 轻微传感器噪声 —— 摄像头本底

输出：`_对话与产物\\模型\\demo_video\\demo_faces.mp4`（1280×720，12fps，每张 8 秒）
不放进 git（`_对话与产物/` 已在 .gitignore 里）。
"""
from __future__ import annotations

import csv
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import score_generated as sg  # noqa: E402

OUT_DIR = sg.WS / "_对话与产物" / "模型" / "demo_video"
W, H, FPS, SEC = 1280, 720, 12, 8
LETTERBOX = (18, 20, 24)


def pick_files() -> list[Path]:
    """从演示素材清单里取 picked=yes 的生成图（按分数从高到低，开场放最有辨识度的）。"""
    csv_path = sg.OUT_DIR / "演示素材清单.csv"
    rows = []
    with open(csv_path, encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            if r.get("picked") == "yes" and r.get("kind") == "gen":
                rows.append(r)
    rows.sort(key=lambda r: -float(r["score"]))
    return [sg.GEN / r["file"] for r in rows]


def frame_at(img: np.ndarray, t: float, rng: np.random.Generator) -> np.ndarray:
    """把方图放进 16:9，按 t∈[0,1] 做缓慢推近 + 曝光呼吸 + 噪声。"""
    zoom = 1.0 + 0.03 * t
    h, w = img.shape[:2]
    s = (H * zoom) / h
    big = cv2.resize(img, (int(w * s), int(h * s)), interpolation=cv2.INTER_CUBIC)
    y0 = max(0, (big.shape[0] - H) // 2)
    x0 = max(0, (big.shape[1] - W // 2) // 2)
    crop = big[y0:y0 + H, x0:x0 + W // 2] if big.shape[1] > W // 2 else big[:, :W // 2]
    crop = cv2.resize(crop, (W // 2, H), interpolation=cv2.INTER_AREA)

    canvas = np.zeros((H, W, 3), np.uint8)
    canvas[:] = LETTERBOX
    # 背景：同图强模糊压暗，模拟视频通话的背景虚化
    bg = cv2.resize(crop, (W // 16, H // 16), interpolation=cv2.INTER_AREA)
    bg = cv2.GaussianBlur(bg, (0, 0), 3)
    bg = cv2.resize(bg, (W, H), interpolation=cv2.INTER_LINEAR)
    canvas = (bg.astype(np.float32) * 0.42 + np.array(LETTERBOX, np.float32) * 0.58).astype(np.uint8)
    x = (W - crop.shape[1]) // 2
    canvas[:, x:x + crop.shape[1]] = crop

    f = canvas.astype(np.float32) + 1.5 * np.sin(2 * np.pi * 0.35 * t)
    f += rng.normal(0, 1.2, f.shape)
    return np.clip(f, 0, 255).astype(np.uint8)


def main() -> int:
    files = pick_files()
    if not files:
        print("清单里没有 picked=yes 的生成图，先跑 demo_pick.py", flush=True)
        return 1
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUT_DIR / "demo_faces.mp4"
    vw = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), FPS, (W, H))
    if not vw.isOpened():
        print("VideoWriter 打不开 mp4v", flush=True)
        return 1

    total = 0
    rng = np.random.default_rng(11)
    for img_path in files:
        img = sg.imread(img_path)
        if img is None:
            print(f"  读不到 {img_path.name}", flush=True)
            continue
        n = FPS * SEC
        for i in range(n):
            vw.write(frame_at(img, i / max(1, n - 1), rng))
            total += 1
        # 两段之间插 6 帧黑场淡出，切换不突兀
        for k in range(6):
            fade = np.zeros((H, W, 3), np.uint8)
            vw.write(fade)
            total += 1
        print(f"  + {img_path.name} ({n} 帧)", flush=True)
    vw.release()

    size = path.stat().st_size / 1e6
    print(f"[done] {path}  {total} 帧  {size:.1f} MB  {total / FPS:.0f} 秒", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
