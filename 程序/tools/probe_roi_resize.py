"""验证「人工框选的 ROI 跟随窗口缩放」。

自动定位本来每帧重算，窗口怎么变都跟得上；容易出问题的是**人工框选**：
用户框好人像之后去拉窗口，框如果还按旧像素停着，就指到肩膀或墙上了。

这个探针做三件事：
1. 抓一帧，用 YuNet 找到人脸，按人脸框锁定 ROI（模拟人工框选）；
2. 把目标窗口拉宽、拉高、再缩回，每一步都抓帧；
3. 每次都检查"框里还有没有人脸"，并打印 ROI 与尺寸，肉眼也能对。

跑：python tools\\probe_roi_resize.py --title "SY-FACE" --seconds 8
"""

from __future__ import annotations

import argparse
import asyncio
import ctypes
import sys
import time
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

from client.capture import VideoSource  # noqa: E402
from client.facedet import FaceDet  # noqa: E402
from shared.imgio import decode_image  # noqa: E402
from tools.probe_windows import enum_windows  # noqa: E402

_u32 = ctypes.WinDLL("user32", use_last_error=True)
_u32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
_u32.SetWindowPos.argtypes = [
    wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
    ctypes.c_int, ctypes.c_int, ctypes.c_uint,
]
_u32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]


def client_size(hwnd: int) -> tuple[int, int]:
    r = wintypes.RECT()
    _u32.GetClientRect(wintypes.HWND(hwnd), ctypes.byref(r))
    return r.right, r.bottom


def find_hwnd(substr: str) -> int:
    hits = [w for w in enum_windows() if substr.lower() in (w.title or "").lower()]
    if not hits:
        raise SystemExit(f"[FAIL] 找不到标题含 {substr!r} 的窗口")
    return hits[0].hwnd


def window_rect(hwnd: int) -> tuple[int, int, int, int]:
    r = wintypes.RECT()
    _u32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(r))
    return r.left, r.top, r.right - r.left, r.bottom - r.top


def resize_window(hwnd: int, w: int, h: int) -> None:
    x, y, _w, _h = window_rect(hwnd)
    # SWP_NOMOVE=0x2 | SWP_NOZORDER=0x4 | SWP_NOACTIVATE=0x10
    _u32.SetWindowPos(wintypes.HWND(hwnd), None, x, y, w, h, 0x2 | 0x4 | 0x10)


async def grab_one(vs: VideoSource, q: asyncio.Queue, timeout: float = 3.0) -> np.ndarray:
    """取一帧（丢掉队列里积压的旧帧，只要最新的）。"""
    deadline = time.time() + timeout
    img = None
    while time.time() < deadline:
        try:
            item = await asyncio.wait_for(q.get(), timeout=0.5)
        except asyncio.TimeoutError:
            continue
        payload = item[0] if isinstance(item, tuple) else item
        img = decode_image(payload)
    if img is None:
        raise SystemExit("[FAIL] 3 秒内没抓到帧（窗口被最小化？）")
    return img


def face_ratio(det: FaceDet, img: np.ndarray) -> tuple[float, int]:
    return det.biggest_ratio(img)


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--title", default="SY-FACE")
    ap.add_argument("--seconds", type=float, default=8.0)
    args = ap.parse_args()

    hwnd = find_hwnd(args.title)
    x0, y0, w0, h0 = window_rect(hwnd)
    print(f"目标窗口 hwnd={hwnd} 尺寸={w0}x{h0}")

    det = FaceDet()
    vs = VideoSource(hwnd=hwnd, fps=12.0, auto_roi=False, min_roi_px=160)
    loop = asyncio.get_running_loop()
    q: asyncio.Queue = asyncio.Queue(maxsize=4)
    vs.start(loop, q)
    await asyncio.sleep(0.8)

    fails: list[str] = []

    # 1) 抓一帧，按人脸框锁定 ROI（模拟用户在界面上框选）
    #    注意：锁定 ROI 之后 VideoSource 发出来的是**裁剪后的 ROI**，不再是整窗，
    #    所以后面每一步都直接在这块裁剪图上找人脸——它在，就说明框还盖着人。
    img = await grab_one(vs, q)
    faces = det.detect(img)
    if not faces:
        print("[FAIL] 首帧没检测到人脸，换个有人的窗口再测")
        vs.stop()
        return 1
    fx, fy, fw, fh = faces[0][:4]
    margin = int(max(fw, fh) * 0.25)
    box = (max(0, fx - margin), max(0, fy - margin), fw + 2 * margin, fh + 2 * margin)
    vs.set_roi(box, "探针框选")
    print(f"锁定 ROI={vs.roi} 归一化={getattr(vs, '_roi_norm', None)}")
    ratio0, n0 = det.biggest_ratio(img[box[1]:box[1] + box[3], box[0]:box[0] + box[2]])
    print(f"框内人脸占比（缩前）：{ratio0:.3f} n={n0}")

    # 2) 拉宽、拉高、缩回，每步都核对"发出去的这块图里还有没有人脸"
    steps = [
        ("拉宽 +40%", int(w0 * 1.4), h0),
        ("拉高 +30%", int(w0 * 1.4), int(h0 * 1.3)),
        ("缩回原尺寸", w0, h0),
        ("缩小到 70%", int(w0 * 0.7), int(h0 * 0.7)),
        ("恢复原尺寸", w0, h0),
    ]
    for label, nw, nh in steps:
        resize_window(hwnd, nw, nh)
        await asyncio.sleep(0.9)
        img = await grab_one(vs, q)
        roi = vs.roi or (0, 0, 0, 0)
        cw, ch = client_size(hwnd)
        inside = roi[0] >= 0 and roi[1] >= 0 and roi[0] + roi[2] <= cw + 2 and roi[1] + roi[3] <= ch + 2
        ratio, n = det.biggest_ratio(img)
        # 判据一：框还在画面内；判据二：发出去的裁剪图里人脸占比没有被稀释掉
        ok = inside and n >= 1 and ratio >= ratio0 * 0.5
        print(
            f"[{'PASS' if ok else 'FAIL'}] {label}: 客户区 {cw}x{ch} ROI={roi} "
            f"发出图 {img.shape[1]}x{img.shape[0]} 人脸占比={ratio:.3f} n={n}"
        )
        if not ok:
            fails.append(label)

    vs.stop()
    await asyncio.sleep(0.3)
    resize_window(hwnd, w0, h0)
    print()
    if fails:
        print("失败步骤：" + "、".join(fails))
        return 1
    print("全部步骤通过：窗口怎么缩放，人工框选的 ROI 都跟着画面走")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
