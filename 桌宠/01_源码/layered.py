"""Win32 逐像素 Alpha 分层窗口（UpdateLayeredWindow）+ 轻量消息封装。

为什么不用 WinForms 的 TransparencyKey：颜色键控没有抗锯齿，玻璃球边缘会碎；
UpdateLayeredWindow 支持真正的 per-pixel alpha，圆形边缘才干净，球外 alpha=0
的像素也会让鼠标穿透到桌面。
"""
from __future__ import annotations

import ctypes
import traceback
from ctypes import wintypes as wt

import numpy as np
from PIL import Image

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

LONG_PTR = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LONG_PTR, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wt.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wt.HINSTANCE),
        ("hIcon", wt.HICON),
        ("hCursor", wt.HANDLE),
        ("hbrBackground", wt.HBRUSH),
        ("lpszMenuName", wt.LPCWSTR),
        ("lpszClassName", wt.LPCWSTR),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wt.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
        ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
        ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", ctypes.c_long),
        ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", wt.DWORD),
        ("biClrImportant", wt.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", ctypes.c_ubyte * 4)]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]


class TRACKMOUSEEVENT(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("dwFlags", wt.DWORD),
                ("hwndTrack", wt.HWND), ("dwHoverTime", wt.DWORD)]


WS_POPUP = 0x80000000
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_TOPMOST = 0x00000008
WS_EX_NOACTIVATE = 0x08000000
SW_HIDE = 0
SW_SHOWNA = 8
HWND_TOPMOST = -1
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SWP_NOZORDER = 0x0004
SWP_SHOWWINDOW = 0x0040
ULW_ALPHA = 0x00000002
AC_SRC_OVER = 0
AC_SRC_ALPHA = 1
WDA_NONE = 0
WDA_EXCLUDEFROMCAPTURE = 0x00000011
WM_DESTROY = 0x0002
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_RBUTTONUP = 0x0205
WM_MOUSELEAVE = 0x02A3
WM_SETCURSOR = 0x0020
WM_TIMER = 0x0113
WM_HOTKEY = 0x0312
TME_LEAVE = 0x00000002
IDC_ARROW = 32512
IDC_HAND = 32649
VK_LBUTTON = 0x01
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002


def _proto():
    user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    user32.DefWindowProcW.restype = LONG_PTR
    user32.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
                                       ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                       wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
    user32.CreateWindowExW.restype = wt.HWND
    user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
    user32.RegisterClassW.restype = wt.WORD
    user32.TrackMouseEvent.argtypes = [ctypes.POINTER(TRACKMOUSEEVENT)]
    user32.TrackMouseEvent.restype = wt.BOOL
    user32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, wt.UINT]
    user32.SetWindowPos.restype = wt.BOOL
    user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wt.BOOL
    user32.UpdateLayeredWindow.argtypes = [wt.HWND, wt.HDC, ctypes.POINTER(wt.POINT),
                                           ctypes.POINTER(wt.SIZE), wt.HDC,
                                           ctypes.POINTER(wt.POINT), wt.DWORD,
                                           ctypes.POINTER(BLENDFUNCTION), wt.DWORD]
    user32.UpdateLayeredWindow.restype = wt.BOOL
    user32.GetDC.argtypes = [wt.HWND]
    user32.GetDC.restype = wt.HDC
    user32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
    user32.SetTimer.argtypes = [wt.HWND, ctypes.c_size_t, wt.UINT, wt.LPVOID]
    user32.SetTimer.restype = ctypes.c_size_t
    user32.KillTimer.argtypes = [wt.HWND, ctypes.c_size_t]
    user32.SetCapture.argtypes = [wt.HWND]
    user32.ReleaseCapture.argtypes = []
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
    user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
    user32.SetWindowDisplayAffinity.argtypes = [wt.HWND, wt.DWORD]
    user32.SystemParametersInfoW.argtypes = [wt.UINT, wt.UINT, wt.LPVOID, wt.UINT]
    user32.LoadCursorW.argtypes = [wt.HINSTANCE, wt.LPCWSTR]
    user32.LoadCursorW.restype = wt.HANDLE
    user32.SetCursor.argtypes = [wt.HANDLE]
    user32.SetCursor.restype = wt.HANDLE
    user32.SetForegroundWindow.argtypes = [wt.HWND]
    user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    user32.GetAsyncKeyState.restype = ctypes.c_short
    user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
    user32.GetMessageW.restype = ctypes.c_int
    user32.PeekMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT, wt.UINT]
    user32.PeekMessageW.restype = wt.BOOL
    user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
    user32.DispatchMessageW.restype = LONG_PTR
    gdi32.CreateDIBSection.argtypes = [wt.HDC, ctypes.POINTER(BITMAPINFO), wt.UINT,
                                       ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD]
    gdi32.CreateDIBSection.restype = wt.HBITMAP
    gdi32.CreateCompatibleDC.argtypes = [wt.HDC]
    gdi32.CreateCompatibleDC.restype = wt.HDC
    gdi32.SelectObject.argtypes = [wt.HDC, wt.HANDLE]
    gdi32.SelectObject.restype = wt.HANDLE
    gdi32.DeleteObject.argtypes = [wt.HANDLE]
    gdi32.DeleteDC.argtypes = [wt.HDC]
    gdi32.CreateEllipticRgn.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
    gdi32.CreateEllipticRgn.restype = wt.HANDLE
    user32.SetWindowRgn.argtypes = [wt.HWND, wt.HANDLE, wt.BOOL]
    user32.SetWindowRgn.restype = ctypes.c_int


_proto()
_PROCS: dict[str, object] = {}


def _load_cursor(res_id: int):
    return user32.LoadCursorW(None, ctypes.cast(ctypes.c_void_p(res_id), wt.LPCWSTR))


SCALE: float | None = None
WORK_OVERRIDE: tuple[int, int, int, int] | None = None


def set_environment(scale: float, work=None):
    """在 WinForms 可能改动进程 DPI 感知之前，把实测的 缩放/工作区 固化下来。"""
    global SCALE, WORK_OVERRIDE
    SCALE = float(scale)
    WORK_OVERRIDE = tuple(work) if work else None


def dpi_scale() -> float:
    """物理屏幕宽 / 工作区逻辑宽 = 系统缩放（150% -> 1.5）。

    不依赖进程 DPI 感知模式，WinForms / 分层窗口都能用同一套物理坐标。
    """
    r = wt.RECT()
    user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0)
    logical = r.right - r.left
    physical = int(user32.GetSystemMetrics(0))
    if logical > 0 and physical > 0:
        return max(1.0, min(3.0, physical / logical))
    return 1.0


class _MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT),
                ("rcWork", wt.RECT), ("dwFlags", wt.DWORD)]


def _monitor_work_area(x: int, y: int) -> tuple[int, int, int, int] | None:
    """点 (x, y) 所在显示器的物理工作区。

    2026-12-10：`work_area()` 原来只问 SPI_GETWORKAREA（= 主屏），球拖到副屏
    会被 `_clamp` 夹回主屏。这里按点找显示器，坐标换算与主屏那条保持同一尺度。
    """
    try:
        pt = wt.POINT(int(x), int(y))
        # MONITOR_DEFAULTTONEAREST：点在任何屏幕之外也返回最近的那块
        hmon = user32.MonitorFromPoint(pt, 2)
        if not hmon:
            return None
        mi = _MONITORINFO()
        mi.cbSize = ctypes.sizeof(_MONITORINFO)
        if not user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            return None
        r = mi.rcWork
        if r.right <= r.left or r.bottom <= r.top:
            return None
        k = dpi_scale()
        return (int(r.left * k), int(r.top * k), int(r.right * k), int(r.bottom * k))
    except Exception:
        return None


def work_area(at: tuple[int, int] | None = None) -> tuple[int, int, int, int]:
    """工作区 (左, 上, 右, 下)。

    `at` 给了就取"这个点所在显示器"的工作区（副屏也能放球）；不给仍按主屏，
    与原来的 SPI_GETWORKAREA 行为一致。
    """
    if WORK_OVERRIDE is not None:
        return WORK_OVERRIDE
    if at is not None:
        got = _monitor_work_area(int(at[0]), int(at[1]))
        if got is not None:
            return got
    r = wt.RECT()
    user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0)  # SPI_GETWORKAREA
    if r.right <= r.left or r.bottom <= r.top:
        return 0, 0, 2560, 1440
    k = dpi_scale()
    return (int(r.left * k), int(r.top * k), int(r.right * k), int(r.bottom * k))


def cursor_pos() -> tuple[int, int]:
    p = wt.POINT()
    user32.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


PM_REMOVE = 0x0001


def run_message_loop(should_continue=None) -> None:
    """阻塞式消息循环：有消息立即处理，不再 sleep 轮询（那是拖动延迟的大头）。"""
    msg = wt.MSG()
    while True:
        if should_continue is not None and not should_continue():
            break
        ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
        if ret <= 0:
            break
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))


def pump_messages() -> int:
    """处理本线程已排队的消息，返回处理条数。"""
    n = 0
    msg = wt.MSG()
    while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))
        n += 1
    return n


def set_capture_visible(hwnd, visible: bool):
    user32.SetWindowDisplayAffinity(hwnd, WDA_NONE if visible else WDA_EXCLUDEFROMCAPTURE)


class LayerWindow:
    _seq = 0

    def __init__(self, label: str, w: int, h: int, click_through: bool = False,
                 exclude_capture: bool = True, cursor: int = IDC_ARROW,
                 circle_region: bool = False):
        self.label = label
        self.w = int(w)
        self.h = int(h)
        self.cursor = cursor
        self.on_message = None
        self._visible = False
        self._tracking = False
        self._screen_dc = None
        self._memdc = None
        self._dib = None
        self._old = None
        self._bits = None
        self._dib_size = (0, 0)
        self._proc = WNDPROC(self._wndproc)
        LayerWindow._seq += 1
        cls = f"DGBallPreview_{LayerWindow._seq}"
        _PROCS[cls] = self._proc

        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSW()
        wc.style = 0
        wc.lpfnWndProc = self._proc
        wc.hInstance = hinst
        wc.hCursor = None
        wc.lpszClassName = cls
        user32.RegisterClassW(ctypes.byref(wc))

        ex = WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_TOPMOST | WS_EX_NOACTIVATE
        if click_through:
            ex |= WS_EX_TRANSPARENT
        self.hwnd = user32.CreateWindowExW(ex, cls, label, WS_POPUP,
                                           0, 0, self.w, self.h, None, None, hinst, None)
        if not self.hwnd:
            raise OSError(f"CreateWindowExW failed: {ctypes.get_last_error()}")
        self._screen_dc = user32.GetDC(None)
        try:
            # 关掉 DWM 非客户区渲染、边框色、自动圆角（Win11 会给窗口补方形边/阴影）
            _dwm = ctypes.windll.dwmapi
            _policy = ctypes.c_int(1)  # DWMNCRP_DISABLED
            _dwm.DwmSetWindowAttribute(self.hwnd, 2, ctypes.byref(_policy), 4)
            _noborder = ctypes.c_uint(0xFFFFFFFE)  # DWMWA_COLOR_NONE
            _dwm.DwmSetWindowAttribute(self.hwnd, 34, ctypes.byref(_noborder), 4)
            _noround = ctypes.c_int(1)  # DWMWCP_DONOTROUND
            _dwm.DwmSetWindowAttribute(self.hwnd, 33, ctypes.byref(_noround), 4)
        except Exception:
            pass
        if circle_region:
            try:
                _rgn = gdi32.CreateEllipticRgn(1, 1, self.w - 1, self.h - 1)
                user32.SetWindowRgn(self.hwnd, _rgn, True)
            except Exception:
                pass
        if exclude_capture:
            user32.SetWindowDisplayAffinity(self.hwnd, WDA_EXCLUDEFROMCAPTURE)

    # ---------------------------------------------------------- 绘制
    def _ensure_dib(self):
        if self._dib_size == (self.w, self.h) and self._memdc:
            return
        self._release_dib()
        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = self.w
        bmi.bmiHeader.biHeight = -self.h
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0
        bits = ctypes.c_void_p()
        self._dib = gdi32.CreateDIBSection(None, ctypes.byref(bmi), 0,
                                           ctypes.byref(bits), None, 0)
        self._bits = bits
        self._memdc = gdi32.CreateCompatibleDC(None)
        self._old = gdi32.SelectObject(self._memdc, self._dib)
        self._dib_size = (self.w, self.h)

    def _release_dib(self):
        if self._memdc:
            if self._old:
                gdi32.SelectObject(self._memdc, self._old)
            gdi32.DeleteDC(self._memdc)
        if self._dib:
            gdi32.DeleteObject(self._dib)
        self._memdc = None
        self._dib = None
        self._old = None
        self._bits = None
        self._dib_size = (0, 0)

    def set_image(self, img: Image.Image, alpha: float = 1.0, x=None, y=None):
        if img.size != (self.w, self.h):
            raise ValueError(f"size mismatch {img.size} != {(self.w, self.h)}")
        self._ensure_dib()
        rgba = np.asarray(img.convert("RGBA"), dtype=np.uint16)
        if alpha < 1.0:
            rgba[..., 3] = (rgba[..., 3] * max(0.0, min(1.0, alpha))).astype(np.uint16)
        a = rgba[..., 3:4]
        rgb = (rgba[..., :3] * a // 255).astype(np.uint8)
        bgra = np.empty((self.h, self.w, 4), dtype=np.uint8)
        bgra[..., 0] = rgb[..., 2]
        bgra[..., 1] = rgb[..., 1]
        bgra[..., 2] = rgb[..., 0]
        bgra[..., 3] = rgba[..., 3].astype(np.uint8)
        ctypes.memmove(self._bits, bgra.tobytes(), bgra.nbytes)
        size = wt.SIZE(self.w, self.h)
        src = wt.POINT(0, 0)
        blend = BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
        dst = None if x is None or y is None else wt.POINT(int(x), int(y))
        user32.UpdateLayeredWindow(self.hwnd, self._screen_dc,
                                   None if dst is None else ctypes.byref(dst),
                                   ctypes.byref(size),
                                   self._memdc, ctypes.byref(src), 0,
                                   ctypes.byref(blend), ULW_ALPHA)

    # ---------------------------------------------------------- 位置/显隐
    def resize(self, w: int, h: int):
        self.w, self.h = int(w), int(h)
        user32.SetWindowPos(self.hwnd, None, 0, 0, self.w, self.h,
                            SWP_NOMOVE | SWP_NOACTIVATE)

    def move(self, x: int, y: int):
        # 拖动时只改位置，不重排 Z 序（每次 HWND_TOPMOST 会让 DWM 重新合成，拖起来发涩）
        user32.SetWindowPos(self.hwnd, None, int(x), int(y), 0, 0,
                            SWP_NOSIZE | SWP_NOACTIVATE | SWP_NOZORDER)

    def move_behind(self, other_hwnd):
        user32.SetWindowPos(self.hwnd, other_hwnd, 0, 0, 0, 0,
                            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)

    def show(self):
        user32.ShowWindow(self.hwnd, SW_SHOWNA)
        self._visible = True

    def hide(self):
        user32.ShowWindow(self.hwnd, SW_HIDE)
        self._visible = False

    @property
    def visible(self):
        return self._visible

    def rect(self) -> tuple[int, int, int, int]:
        r = wt.RECT()
        user32.GetWindowRect(self.hwnd, ctypes.byref(r))
        return r.left, r.top, r.right, r.bottom

    def start_timer(self, ms: int, tid: int = 1):
        user32.SetTimer(self.hwnd, tid, ms, None)

    def stop_timer(self, tid: int = 1):
        user32.KillTimer(self.hwnd, tid)

    def destroy(self):
        self._release_dib()
        if self._screen_dc:
            user32.ReleaseDC(None, self._screen_dc)
            self._screen_dc = None
        if self.hwnd:
            user32.DestroyWindow(self.hwnd)
            self.hwnd = None

    def _wndproc(self, hwnd, msg, wp, lp):
        try:
            if self.on_message is not None:
                handled = self.on_message(hwnd, msg, wp, lp)
                if handled is not None:
                    return handled
            if msg == WM_SETCURSOR:
                cur = _load_cursor(self.cursor)
                if cur:
                    user32.SetCursor(cur)
                return 1
            if msg == WM_MOUSEMOVE and not self._tracking:
                tme = TRACKMOUSEEVENT(ctypes.sizeof(TRACKMOUSEEVENT), TME_LEAVE, hwnd, 0)
                user32.TrackMouseEvent(ctypes.byref(tme))
                self._tracking = True
            if msg == WM_MOUSELEAVE:
                self._tracking = False
        except Exception:
            traceback.print_exc()
        return user32.DefWindowProcW(hwnd, msg, wp, lp)

# ---------------------------------------------------------------- 全局热键
HWND_MESSAGE = -3
WM_HOTKEY = 0x0312
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008


class HotkeyWindow:
    """message-only 窗口，只用来收 WM_HOTKEY。"""

    def __init__(self, on_hotkey):
        self.on_hotkey = on_hotkey
        self._ids: list[int] = []
        self._proc = WNDPROC(self._wndproc)
        self._cls = f"DGBallHotkey_{id(self)}"
        _PROCS[self._cls] = self._proc
        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSW()
        wc.lpfnWndProc = self._proc
        wc.hInstance = hinst
        wc.lpszClassName = self._cls
        user32.RegisterClassW(ctypes.byref(wc))
        self.hwnd = user32.CreateWindowExW(0, self._cls, "hotkey", 0, 0, 0, 0, 0,
                                           wt.HWND(HWND_MESSAGE), None, hinst, None)
        user32.RegisterHotKey.argtypes = [wt.HWND, ctypes.c_int, wt.UINT, wt.UINT]
        user32.RegisterHotKey.restype = wt.BOOL
        user32.UnregisterHotKey.argtypes = [wt.HWND, ctypes.c_int]

    def register(self, hid: int, mods: int, vk: int) -> bool:
        ok = bool(user32.RegisterHotKey(self.hwnd, hid, mods, vk))
        if ok:
            self._ids.append(hid)
        return ok

    def _wndproc(self, hwnd, msg, wp, lp):
        try:
            if msg == WM_HOTKEY:
                self.on_hotkey(int(wp))
                return 0
        except Exception:
            traceback.print_exc()
        return user32.DefWindowProcW(hwnd, msg, wp, lp)

    def destroy(self):
        for hid in self._ids:
            try:
                user32.UnregisterHotKey(self.hwnd, hid)
            except Exception:
                pass
        if self.hwnd:
            user32.DestroyWindow(self.hwnd)
            self.hwnd = None
