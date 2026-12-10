"""用 PrintWindow 抓取指定窗口的自身画面（即使被其它窗口遮挡）。

为什么需要它：WGC 抓的是"屏幕上合成后的像素"，窗口一旦被浏览器/微信压住就抓不到，
而答辩截图、Issue 复现都需要"我们程序长什么样"的稳定证据。PrintWindow 让窗口
自己重绘到内存 DC，不依赖它是否在前台。

用法：
    python tools/grab_window.py --title 声影鉴真 --out out/ui_shot.png
"""

from __future__ import annotations

import argparse
import ctypes
import sys
from ctypes import wintypes
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from shared.imgio import imwrite  # noqa: E402
from tools.probe_windows import enum_windows  # noqa: E402

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

PW_RENDERFULLCONTENT = 0x00000002
SRCCOPY = 0x00CC0020
DIB_RGB_COLORS = 0


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


def grab(hwnd: int) -> np.ndarray | None:
    rect = wintypes.RECT()
    if not user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
        return None
    w, h = rect.right - rect.left, rect.bottom - rect.top
    if w <= 0 or h <= 0:
        return None

    hdc_screen = user32.GetDC(None)
    hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
    hbmp = gdi32.CreateCompatibleBitmap(hdc_screen, w, h)
    gdi32.SelectObject(hdc_mem, hbmp)

    # 窗口自己重绘到内存 DC；PW_RENDERFULLCONTENT 才能拿到 DWM 合成的内容（Qt/Electron 必需）
    ok = user32.PrintWindow(wintypes.HWND(hwnd), hdc_mem, PW_RENDERFULLCONTENT)

    bi = BITMAPINFO()
    bi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bi.bmiHeader.biWidth = w
    bi.bmiHeader.biHeight = -h  # 负值 = 自上而下，省一次翻转
    bi.bmiHeader.biPlanes = 1
    bi.bmiHeader.biBitCount = 32
    bi.bmiHeader.biCompression = 0

    buf = ctypes.create_string_buffer(w * h * 4)
    gdi32.GetDIBits(hdc_mem, hbmp, 0, h, buf, ctypes.byref(bi), DIB_RGB_COLORS)
    gdi32.DeleteObject(hbmp)
    gdi32.DeleteDC(hdc_mem)
    user32.ReleaseDC(None, hdc_screen)

    if not ok:
        return None
    img = np.frombuffer(buf, dtype=np.uint8).reshape(h, w, 4)[:, :, :3]
    return np.ascontiguousarray(img)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--title", default="", help="窗口标题子串")
    ap.add_argument("--hwnd", type=int, default=0)
    ap.add_argument("--out", default="out/ui_shot.png")
    args = ap.parse_args()

    hwnd = args.hwnd
    if not hwnd:
        for w in enum_windows():
            if args.title and args.title in (w.title or ""):
                hwnd = w.hwnd
                break
    if not hwnd:
        print("未找到窗口")
        return 1

    img = grab(hwnd)
    if img is None:
        print("PrintWindow 失败（该窗口可能不允许被捕获）")
        return 1
    path = Path(args.out)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not imwrite(path, img):
        print("写图失败")
        return 1
    print(f"已保存 {path} ({img.shape[1]}x{img.shape[0]})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
