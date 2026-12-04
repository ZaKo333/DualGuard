"""把一段视频循环播在一个普通窗口里，专门当"真机复跑"的靶子。

为什么需要它：闸门（`sharpen_min_face_px`）只在**真实采集链路**里生效——
离线的 `probe_face_variants.py` 是自己裁补丁、自己送模型，根本不经过
`client/capture.py` 的锐化分支，所以用它验证闸门等于没验证。

用法：

    python tools/play_video_window.py --video "..\\鉴真基线测试\\视频\\B\\B-real--04_mid-b04.mp4" --title SY-B04-靶子
    # 另开一个终端：
    python -m client.app --title SY-B04 --seconds 60
    # 然后看服务端会话统计里的 sharpened_frames

窗口尺寸默认按视频原始尺寸，超过 1400 就等比缩（和会议窗接近，比原始小一号时
闸门更容易被触发，正好能压测 150px 这条线）。
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import cv2

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--title", default="SY-PLAY-靶子")
    ap.add_argument("--seconds", type=float, default=300.0, help="总时长，0=一直播到手动关")
    ap.add_argument("--max-side", type=int, default=1400)
    ap.add_argument("--autosize", action="store_true",
                    help="窗口客户区严格等于视频尺寸（不缩放、不加黑边）。"
                         "做闸门实验必须用它：NORMAL 会把视频缩进窗口，人脸跟着变小，"
                         "测出来的就不是原来那条片子的人脸像素了。")
    ap.add_argument("--fps", type=float, default=0.0, help="0=按视频原帧率")
    ap.add_argument("--crop-h", type=int, default=0,
                    help="居中裁一条高 N 像素的横带、保持 1:1（不缩放）。"
                         "竖屏 1080×1920 放不进 1440 屏时用它：直接缩到 0.69 会把脸从 "
                         "219px 缩到 150px，GenD 分数从 0.94 掉到 0.83，演示就判不出来了。")
    args = ap.parse_args()

    src = Path(args.video)
    if not src.exists():
        print(f"[FAIL] 找不到视频：{src}")
        return 2

    cap = cv2.VideoCapture(str(src))
    if not cap.isOpened():
        print(f"[FAIL] 打不开视频：{src}")
        return 2

    fps = args.fps or (cap.get(cv2.CAP_PROP_FPS) or 12.0)
    delay = 1.0 / max(fps, 1.0)
    win = args.title
    cv2.namedWindow(win, cv2.WINDOW_AUTOSIZE if args.autosize else cv2.WINDOW_NORMAL)
    sized = [False]
    if args.autosize:
        args.max_side = 0  # 不缩放，否则客户区就不是视频原尺寸了

    frames = 0
    t0 = time.perf_counter()
    loop = 0
    while True:
        ok, frame = cap.read()
        if not ok:
            loop += 1
            cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            ok, frame = cap.read()
            if not ok:
                print("[FAIL] 视频读不出帧")
                break
        h, w = frame.shape[:2]
        if args.crop_h and h > args.crop_h:
            # 1:1 居中裁横带：画面不变形、人脸像素不被缩小
            y0 = (h - args.crop_h) // 2
            frame = frame[y0:y0 + args.crop_h, :]
        if args.max_side and max(h, w) > args.max_side:
            k = args.max_side / max(h, w)
            frame = cv2.resize(frame, (int(w * k), int(h * k)), interpolation=cv2.INTER_AREA)
        if not sized[0]:
            # namedWindow 默认给 320×240，不显式设一次的话窗口小得连脸都塞不下，
            # 靶子就白搭了（闸门看的是"窗口里的人脸有多大"）。
            cv2.resizeWindow(win, frame.shape[1], frame.shape[0])
            sized[0] = True
        cv2.imshow(win, frame)
        frames += 1
        if args.seconds and (time.perf_counter() - t0) >= args.seconds:
            break
        # waitKey 既刷新窗口又处理关闭；返回 27 = Esc
        if cv2.waitKey(max(1, int(delay * 1000))) & 0xFF == 27:
            break

    cap.release()
    cv2.destroyAllWindows()
    print(f"播放结束：{frames} 帧 / {time.perf_counter() - t0:.1f}s / 循环 {loop} 次")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
