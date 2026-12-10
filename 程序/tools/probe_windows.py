"""枚举当前所有可见顶层窗口（纯 ctypes，零依赖）。

用途：M1 阶段确认 WGC(Windows Graphics Capture) 能定位到目标窗口，
并找出腾讯会议 / 任意播放器的窗口标题，供 probe_capture.py 直接引用。

用法：
    python tools/probe_windows.py            # 表格
    python tools/probe_windows.py --json     # JSON（给别的脚本吃）
    python tools/probe_windows.py --filter 腾讯
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import json
import sys
from dataclasses import asdict, dataclass

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
DWMWA_CLOAKED = 14


@dataclass
class WinInfo:
    hwnd: int
    title: str
    cls: str
    pid: int
    exe: str
    rect: tuple[int, int, int, int]
    visible: bool
    minimized: bool
    cloaked: bool

    @property
    def width(self) -> int:
        return self.rect[2] - self.rect[0]

    @property
    def height(self) -> int:
        return self.rect[3] - self.rect[1]

    @property
    def area(self) -> int:
        return max(0, self.width) * max(0, self.height)


def _exe_name(pid: int) -> str:
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wt.DWORD(1024)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return buf.value.rsplit("\\", 1)[-1]
        return ""
    finally:
        kernel32.CloseHandle(h)


def _is_cloaked(hwnd: int) -> bool:
    """UWP/虚拟桌面隐藏的窗口 IsWindowVisible 仍为 True，需要 DWM 属性判定。"""
    try:
        dwm = ctypes.WinDLL("dwmapi")
        val = wt.DWORD(0)
        dwm.DwmGetWindowAttribute(wt.HWND(hwnd), DWMWA_CLOAKED, ctypes.byref(val), ctypes.sizeof(val))
        return bool(val.value)
    except OSError:
        return False


def enum_windows() -> list[WinInfo]:
    out: list[WinInfo] = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def cb(hwnd, _lparam):
        length = user32.GetWindowTextLengthW(hwnd)
        if length == 0:
            return True
        title = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, title, length + 1)

        cls = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, cls, 256)

        pid = wt.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))

        rect = wt.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))

        out.append(
            WinInfo(
                hwnd=int(hwnd),
                title=title.value,
                cls=cls.value,
                pid=int(pid.value),
                exe=_exe_name(int(pid.value)),
                rect=(rect.left, rect.top, rect.right, rect.bottom),
                visible=bool(user32.IsWindowVisible(hwnd)),
                minimized=bool(user32.IsIconic(hwnd)),
                cloaked=_is_cloaked(hwnd),
            )
        )
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    # 只保留"像正常应用窗口"的：可见、未最小化、未被遮挡、有面积
    return [w for w in out if w.visible and not w.cloaked and not w.minimized and w.area > 0]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--filter", default="", help="按标题/进程名子串过滤")
    ap.add_argument("--min-area", type=int, default=0)
    args = ap.parse_args()

    wins = enum_windows()
    if args.filter:
        key = args.filter.lower()
        wins = [w for w in wins if key in w.title.lower() or key in w.exe.lower()]
    wins = [w for w in wins if w.area >= args.min_area]
    wins.sort(key=lambda w: -w.area)

    if args.json:
        print(json.dumps([asdict(w) for w in wins], ensure_ascii=False, indent=2))
        return 0

    if not wins:
        print("没找到匹配窗口。")
        return 1

    print(f"{'hwnd':>10}  {'尺寸':>11}  {'进程':<22} 标题")
    print("-" * 96)
    for w in wins:
        print(f"{w.hwnd:>10}  {w.width:>5}x{w.height:<5}  {w.exe[:22]:<22} {w.title[:52]}")

    meeting = [w for w in wins if "wemeet" in w.exe.lower() or "腾讯会议" in w.title]
    print()
    print("腾讯会议窗口：" + (f"找到 {len(meeting)} 个" if meeting else "未找到（本机未安装/未启动）"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
