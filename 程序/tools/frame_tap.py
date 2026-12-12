r"""把"被采集的那个窗口"的最新一帧写成一个 JPEG 文件，给网页里的实时画面用。

为什么要单独一个进程：
  1. WGC（windows_capture）在同一进程里对同一个 hwnd 开第二次会直接把进程带走
     （实测第二轮 start 时连接被 reset，服务静默退出）；
  2. capture_host 停采集时本来就靠 taskkill 杀子进程，这是验证过不会连带自己的做法。

用法（由 capture_host.py 拉起，一般不手敲）：
    python tools\frame_tap.py --hwnd 463686 --out out\tap.jpg --fps 10 --max-w 960

约定：先把 JPEG 写到 <out>.tmp 再 os.replace 成 <out>，读的一方永远读不到半张图。
"""
from __future__ import annotations

import argparse
import os
import threading
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE.parent


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hwnd", type=int, required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--fps", type=float, default=10.0)
    ap.add_argument("--max-w", type=int, default=960)
    ap.add_argument("--quality", type=int, default=70)
    args = ap.parse_args()

    out = Path(args.out)
    if not out.is_absolute():
        out = (SRC / out) if not str(args.out).startswith("out") else (SRC / args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(out.suffix + ".tmp")

    try:
        import cv2
        import numpy as np
        from windows_capture import WindowsCapture
    except Exception as e:                       # noqa: BLE001
        print(f"[frame-tap] 依赖缺失：{type(e).__name__}: {e}", flush=True)
        return 2

    min_interval = int(1000 / max(args.fps, 1.0))
    last = [0.0]          # 上一个"真帧"的时间，用来限流
    last_write = [0.0]    # 上一次写盘的时间（含复投）
    cached = [None]       # 最近一帧缩好的 BGR，静止画面靠它保活
    lock = threading.Lock()
    written = [0]

    def _write(bgr):
        try:
            ok, enc = cv2.imencode(".jpg", bgr,
                                   [int(cv2.IMWRITE_JPEG_QUALITY), args.quality])
            if not ok:
                return
            with lock:
                tmp.write_bytes(enc.tobytes())
                os.replace(tmp, out)
                last_write[0] = time.time()
            written[0] += 1
            if written[0] in (1, 10) or written[0] % 200 == 0:
                print(f"[frame-tap] 已写 {written[0]} 帧 "
                      f"{bgr.shape[1]}x{bgr.shape[0]}", flush=True)
        except Exception as e:                   # noqa: BLE001
            print(f"[frame-tap] 写盘异常：{type(e).__name__}: {e}", flush=True)


    def _keepalive():
        """WGC 只在画面变化时交付新帧。静止窗口（暂停的视频、静止投屏）只来
        一两帧，之后 /capture/frame.jpg 因为"3 秒没更新"被判过期返回 404，
        网页上的实时画面就一直是黑的。这里每秒把缓存的最后一帧重写一次。"""
        while True:
            time.sleep(0.5)
            bgr = cached[0]
            if bgr is None or time.time() - last_write[0] < 1.2:
                continue
            _write(bgr)

    try:
        cap = WindowsCapture(
            window_hwnd=int(args.hwnd),
            cursor_capture=False,
            minimum_update_interval=min_interval,
        )
    except Exception as e:                       # noqa: BLE001
        print(f"[frame-tap] WGC 初始化失败：{type(e).__name__}: {e}", flush=True)
        return 3

    @cap.event
    def on_frame_arrived(frame, capture_control):     # noqa: ANN001, ARG001
        now = time.time()
        if now - last[0] < min_interval / 1000.0 * 0.9:
            return
        last[0] = now
        try:
            buf = frame.frame_buffer
            if buf is None:
                return
            arr = np.asarray(buf)
            if arr.ndim != 3 or arr.shape[2] < 3:
                return
            bgr = arr[:, :, :3]
            h, w = bgr.shape[:2]
            if w > args.max_w:
                bgr = cv2.resize(bgr, (args.max_w, max(2, round(h * args.max_w / w))),
                                 interpolation=cv2.INTER_AREA)
            cached[0] = bgr.copy()
            _write(bgr)
        except Exception as e:                   # noqa: BLE001
            print(f"[frame-tap] 帧处理异常：{type(e).__name__}: {e}", flush=True)

    @cap.event
    def on_closed():
        # windows_capture 要求必须注册，否则 start() 直接抛 RuntimeError
        print("[frame-tap] 窗口已关闭", flush=True)

    threading.Thread(target=_keepalive, daemon=True, name="tap-keepalive").start()
    print(f"[frame-tap] 开始 hwnd={args.hwnd} -> {out}", flush=True)
    cap.start()                                  # 阻塞在它自己的消息循环里
    return 0


if __name__ == "__main__":
    sys.exit(main())
