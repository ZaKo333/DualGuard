"""液态玻璃渲染（Pillow + numpy）。

球体不是贴图，而是「抓屏 -> 模糊 -> 透镜折射 -> 高光/描边」实时合成，
所以才能真的透出球后面的桌面。
"""
from __future__ import annotations

import ctypes
import math
from ctypes import wintypes as wt
from pathlib import Path

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageGrab

SS = 3  # 球体超采样倍数

CORE_COLORS = {
    "safe": (0, 120, 50),
    "warn": (170, 100, 0),
    "alert": (255, 64, 52),
}

STATE_COLORS = {
    "off": (142, 158, 182),
    "monitoring": (50, 173, 230),   # #32ADE6
    "safe": (0, 150, 64),           # 提亮绿 正常
    "warn": (210, 135, 0),          # 提亮琥珀 中风险
    "alert": (232, 36, 36),         # 提亮红 疑似 AI
}

FONT_UI = Path(r"C:\Windows\Fonts\msyh.ttc")
FONT_UI_BOLD = Path(r"C:\Windows\Fonts\msyhbd.ttc")
FONT_LATIN = Path(r"C:\Windows\Fonts\segoeui.ttf")


# ------------------------------------------------------------------ 基础工具
def screen_grab(x: int, y: int, w: int, h: int) -> Image.Image:
    """抓取屏幕一块（物理像素）。失败/异常时退回全屏裁切或深色占位。"""
    try:
        im = ImageGrab.grab(bbox=(int(x), int(y), int(x + w), int(y + h)))
        if im.size == (int(w), int(h)) and im.convert("RGB").getextrema() != ((0, 0), (0, 0), (0, 0)):
            return im.convert("RGB")
    except Exception:
        pass
    try:
        full = ImageGrab.grab()
        return full.crop((int(x), int(y), int(x + w), int(y + h))).convert("RGB")
    except Exception:
        return Image.new("RGB", (int(w), int(h)), (24, 26, 32))


def screen_size() -> tuple[int, int]:
    try:
        import ctypes

        return (int(ctypes.windll.user32.GetSystemMetrics(0)),
                int(ctypes.windll.user32.GetSystemMetrics(1)))
    except Exception:
        return 2560, 1600


# ---------------------------------------------------------------- 快速抓屏
class _FG_BIH(ctypes.Structure):
    _fields_ = [
        ("biSize", wt.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
        ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
        ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", ctypes.c_long),
        ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", wt.DWORD),
        ("biClrImportant", wt.DWORD),
    ]


class _FG_BI(ctypes.Structure):
    _fields_ = [("bmiHeader", _FG_BIH), ("bmiColors", ctypes.c_ubyte * 4)]


_FG_READY = False


def _fg_init():
    global _FG_READY
    if _FG_READY:
        return
    u = ctypes.windll.user32
    g = ctypes.windll.gdi32
    g.CreateCompatibleDC.argtypes = [wt.HDC]
    g.CreateCompatibleDC.restype = wt.HDC
    g.CreateCompatibleBitmap.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int]
    g.CreateCompatibleBitmap.restype = wt.HANDLE
    g.SelectObject.argtypes = [wt.HDC, wt.HANDLE]
    g.SelectObject.restype = wt.HANDLE
    g.BitBlt.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                         wt.HDC, ctypes.c_int, ctypes.c_int, wt.DWORD]
    g.BitBlt.restype = wt.BOOL
    g.GetDIBits.argtypes = [wt.HDC, wt.HANDLE, wt.UINT, wt.UINT, ctypes.c_void_p,
                            ctypes.POINTER(_FG_BI), wt.UINT]
    g.GetDIBits.restype = ctypes.c_int
    g.DeleteObject.argtypes = [wt.HANDLE]
    g.DeleteDC.argtypes = [wt.HDC]
    u.GetDC.argtypes = [wt.HWND]
    u.GetDC.restype = wt.HDC
    u.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
    _FG_READY = True


def fast_grab(x: int, y: int, w: int, h: int) -> Image.Image:
    """只抓屏幕上一小块（物理像素）。比 ImageGrab 快一个量级，供拖动时实时重建。"""
    import ctypes as _c

    _fg_init()
    u = _c.windll.user32
    g = _c.windll.gdi32
    screen = u.GetDC(None)
    mem = g.CreateCompatibleDC(screen)
    bmp = g.CreateCompatibleBitmap(screen, int(w), int(h))
    old = g.SelectObject(mem, bmp)
    try:
        gdi32_bitblt = g.BitBlt
        gdi32_bitblt(mem, 0, 0, int(w), int(h), screen, int(x), int(y),
                     0x00CC0020)  # SRCCOPY
        bi = _FG_BI()
        bi.bmiHeader.biSize = _c.sizeof(_FG_BIH)
        bi.bmiHeader.biWidth = int(w)
        bi.bmiHeader.biHeight = -int(h)
        bi.bmiHeader.biPlanes = 1
        bi.bmiHeader.biBitCount = 32
        bi.bmiHeader.biCompression = 0
        buf = _c.create_string_buffer(int(w) * int(h) * 4)
        g.GetDIBits(mem, bmp, 0, int(h), buf, _c.byref(bi), 0)
        arr = np.frombuffer(buf.raw, dtype=np.uint8).reshape(int(h), int(w), 4)
        rgb = arr[:, :, [2, 1, 0]]
        return Image.fromarray(rgb.copy(), "RGB")
    finally:
        g.SelectObject(mem, old)
        g.DeleteObject(bmp)
        g.DeleteDC(mem)
        u.ReleaseDC(None, screen)


def grab_rect(x: int, y: int, w: int, h: int) -> Image.Image:
    """抓任意矩形；超出屏幕的部分用边缘像素延展（球贴边时不会出现黑边）。"""
    sw, sh = screen_size()
    x0, y0, x1, y1 = int(x), int(y), int(x + w), int(y + h)
    gx0, gy0 = max(0, x0), max(0, y0)
    gx1, gy1 = min(sw, x1), min(sh, y1)
    if gx1 <= gx0 or gy1 <= gy0:
        return Image.new("RGB", (int(w), int(h)), (24, 26, 32))
    try:
        grab = fast_grab(gx0, gy0, gx1 - gx0, gy1 - gy0)
    except Exception:
        grab = screen_grab(gx0, gy0, gx1 - gx0, gy1 - gy0)
    arr = np.asarray(grab)
    left, top = gx0 - x0, gy0 - y0
    right, bottom = w - arr.shape[1] - left, h - arr.shape[0] - top
    arr = np.pad(arr, ((max(0, top), max(0, bottom)), (max(0, left), max(0, right)), (0, 0)),
                 mode="edge")
    return Image.fromarray(arr, "RGB")


def crop_padded(img: Image.Image, x: int, y: int, w: int, h: int) -> Image.Image:
    """从一张大图里裁一块；越界用边缘像素补齐。"""
    ih, iw = img.size[1], img.size[0]
    x0, y0 = int(x), int(y)
    if x0 >= 0 and y0 >= 0 and x0 + w <= iw and y0 + h <= ih:
        return img.crop((x0, y0, x0 + w, y0 + h)).convert("RGB")
    arr = np.asarray(img.convert("RGB"))
    left, top = max(0, -x0), max(0, -y0)
    right = max(0, x0 + w - iw)
    bottom = max(0, y0 + h - ih)
    arr = np.pad(arr, ((top, bottom), (left, right), (0, 0)), mode="edge")
    sx, sy = x0 + left, y0 + top
    return Image.fromarray(arr[sy:sy + h, sx:sx + w].copy(), "RGB")


def warp_sphere(big: Image.Image, out_size: int, k: float = 0.32,
                chroma: float = 0.006) -> Image.Image:
    """球面透镜映射：越靠边采样越靠外，制造真实的边缘压缩/折射。
    big 是带留边的正方形抓屏；out_size 是球直径（超采样后）。
    """
    arr = np.asarray(big.convert("RGB"), dtype=np.float32)
    bh, bw = arr.shape[:2]
    c_big = (bw - 1) / 2.0
    c_out = (out_size - 1) / 2.0
    yy, xx = np.mgrid[0:out_size, 0:out_size].astype(np.float32)
    dx = (xx - c_out) / (out_size / 2.0)
    dy = (yy - c_out) / (out_size / 2.0)
    r = np.clip(np.sqrt(dx * dx + dy * dy), 0.0, 1.35)
    f = 1.0 + k * np.clip(r, 0.0, 1.0) ** 1.7

    def sample(scale_f):
        sx = c_big + dx * (out_size / 2.0) * f * scale_f
        sy = c_big + dy * (out_size / 2.0) * f * scale_f
        sx = np.clip(sx, 0, bw - 1.001)
        sy = np.clip(sy, 0, bh - 1.001)
        x0 = sx.astype(np.int32)
        y0 = sy.astype(np.int32)
        x1 = np.minimum(x0 + 1, bw - 1)
        y1 = np.minimum(y0 + 1, bh - 1)
        fx = (sx - x0)[..., None]
        fy = (sy - y0)[..., None]
        top = arr[y0, x0] * (1 - fx) + arr[y0, x1] * fx
        bot = arr[y1, x0] * (1 - fx) + arr[y1, x1] * fx
        return top * (1 - fy) + bot * fy

    r_ch = sample(1.0 + chroma * np.clip(r, 0, 1))
    g_ch = sample(1.0)
    b_ch = sample(1.0 - chroma * np.clip(r, 0, 1))
    out = np.stack([r_ch[..., 0], g_ch[..., 1], b_ch[..., 2]], axis=2)
    return Image.fromarray(np.clip(out, 0, 255).astype(np.uint8), "RGB")


def font(size: int, bold: bool = False):
    path = FONT_UI_BOLD if bold else FONT_UI
    try:
        return _font_cache(path, size)
    except Exception:
        try:
            return _font_cache(FONT_LATIN, size)
        except Exception:
            from PIL import ImageFont

            return ImageFont.load_default()


_FONTS: dict[tuple[str, int], object] = {}


def _font_cache(path: Path, size: int):
    from PIL import ImageFont

    key = (str(path), int(size))
    if key not in _FONTS:
        _FONTS[key] = ImageFont.truetype(str(path), int(size))
    return _FONTS[key]


def radial_mask(size: int, cx: float, cy: float, rx: float, ry: float,
                power: float = 2.0, angle: float = 0.0) -> np.ndarray:
    yy, xx = np.mgrid[0:size, 0:size].astype(np.float32)
    x = xx - cx
    y = yy - cy
    if angle:
        ca, sa = math.cos(angle), math.sin(angle)
        x, y = x * ca + y * sa, -x * sa + y * ca
    d = np.sqrt((x / max(rx, 1e-3)) ** 2 + (y / max(ry, 1e-3)) ** 2)
    return np.clip(1.0 - d, 0.0, 1.0) ** power


def annulus_mask(size: int, r0: float, r1: float, power: float = 1.4) -> np.ndarray:
    yy, xx = np.mgrid[0:size, 0:size].astype(np.float32)
    c = (size - 1) / 2.0
    d = np.sqrt((xx - c) ** 2 + (yy - c) ** 2) / (size / 2.0)
    a = np.clip((d - r0) / max(r1 - r0, 1e-3), 0.0, 1.0)
    return a ** power


def alpha_layer(size: int, color: tuple[int, int, int], mask,
                gain: float = 1.0) -> Image.Image:
    a = np.clip(np.asarray(mask, dtype=np.float32) * gain, 0.0, 1.0)
    if a.ndim == 0:
        a = np.full((size, size), float(a), dtype=np.float32)
    layer = Image.new("RGBA", (size, size), color + (0,))
    layer.putalpha(Image.fromarray((a * 255).astype(np.uint8), "L"))
    return layer


def circle_mask(size: int, inset: float = 0.6) -> Image.Image:
    m = Image.new("L", (size, size), 0)
    d = ImageDraw.Draw(m)
    d.ellipse([inset, inset, size - 1 - inset, size - 1 - inset], fill=255)
    return m


# ------------------------------------------------------------------ 状态参数
def _state_intensity(state: str, phase: float, alert_pulse: float) -> float:
    if state == "monitoring":
        return 0.5 + 0.5 * math.sin(phase * math.tau)  # 0..1 呼吸
    if state == "alert":
        return alert_pulse
    return 0.0


# ------------------------------------------------------------------ 球体
PAD = 1.5  # 抓屏留边：球外的桌面也抓进来，边缘折射才有内容可采样


class BallRenderer:
    """抓屏 -> 玻璃合成。

    静态层（白雾/高光/亮边/内暗边）只烘焙一次；
    拖动时用 ss=1 的快速实例（96px 直出，重建约 5–6ms），
    松手后回到 ss=2 全质量（192px 超采样再缩）。
    """

    def __init__(self, size: int, ss: int = 2):
        self.size = int(size)
        self.SS = int(ss)
        self.S = self.size * self.SS
        self.state = "off"
        self._base: Image.Image | None = None
        self._bg: Image.Image | None = None
        self._mask = circle_mask(self.S, 0.35)
        self._overlay = self._make_overlay()
        self._glows = {st: self._make_glow(st)
                       for st in ("off", "monitoring", "safe", "warn", "alert")}
        self._glow = self._glows["off"]

    # -------------------------------------------------- 静态层（一次）
    def _make_overlay(self) -> Image.Image:
        S = self.S
        ov = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        yy, xx = np.mgrid[0:S, 0:S].astype(np.float32) / max(S - 1, 1)
        grad = np.clip(1.0 - (xx * 0.55 + yy * 0.65), 0.0, 1.0)
        ov = Image.alpha_composite(ov, alpha_layer(S, (255, 255, 255), 0.14 + 0.12 * grad, 1.0))

        crescent = Image.new("RGBA", (S, S), (255, 255, 255, 0))
        cd = ImageDraw.Draw(crescent)
        cd.arc([S * 0.11, S * 0.11, S * 0.89, S * 0.89], 208, 332,
               fill=(255, 255, 255, 95), width=max(3, int(S * 0.040)))
        crescent = crescent.filter(ImageFilter.GaussianBlur(S * 0.018))
        ov = Image.alpha_composite(ov, crescent)
        spot = radial_mask(S, S * 0.235, S * 0.185, S * 0.070, S * 0.050,
                           power=1.6, angle=math.radians(-20))
        ov = Image.alpha_composite(ov, alpha_layer(S, (255, 255, 255), spot, 0.34))

        fx = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        dr = ImageDraw.Draw(fx)
        # 深色外发丝：亮背景（白墙、白色壁纸）上也能看清球的轮廓
        dr.ellipse([S * 0.006, S * 0.006, S * 0.994 - 1, S * 0.994 - 1],
                   outline=(8, 12, 20, 150), width=max(2, int(S * 0.010)))
        inset = S * 0.015
        dr.ellipse([inset, inset, S - 1 - inset, S - 1 - inset],
                   outline=(255, 255, 255, 235), width=max(2, int(S * 0.010)))
        dr.arc([S * 0.03, S * 0.03, S * 0.97, S * 0.97], 198, 338,
               fill=(255, 255, 255, 225), width=max(2, int(S * 0.012)))
        dr.arc([S * 0.03, S * 0.03, S * 0.97, S * 0.97], 30, 150,
               fill=(255, 255, 255, 100), width=max(2, int(S * 0.010)))
        inner = [S * 0.048, S * 0.048, S * 0.952, S * 0.952]
        dr.arc(inner, 202, 336, fill=(255, 255, 255, 50), width=max(2, int(S * 0.005)))
        dr.arc(inner, 22, 158, fill=(24, 30, 42, 98), width=max(3, int(S * 0.022)))
        deeper = [S * 0.062, S * 0.062, S * 0.938, S * 0.938]
        dr.arc(deeper, 18, 162, fill=(20, 26, 38, 28), width=max(2, int(S * 0.008)))
        # 不模糊：外圈必须是硬边
        ov = Image.alpha_composite(ov, fx)
        return ov

    def _make_glow(self, state: str) -> Image.Image:
        S = self.S
        color = STATE_COLORS.get(state, STATE_COLORS["off"])
        glow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        if state in ("monitoring", "safe", "warn", "alert"):
            cy = S * 0.58
            outer = {"monitoring": 0.24, "safe": 0.58, "warn": 0.68, "alert": 0.74}[state]
            inner = {"monitoring": 0.26, "safe": 0.92, "warn": 0.94, "alert": 0.96}[state]
            g = radial_mask(S, S * 0.5, cy, S * 0.72, S * 0.72, power=0.65)
            glow = alpha_layer(S, color, g, outer)
            core = radial_mask(S, S * 0.5, cy, S * 0.36, S * 0.36, power=0.8)
            core_color = CORE_COLORS.get(state, color)
            glow = Image.alpha_composite(glow, alpha_layer(S, core_color, core, inner))
            if state == "alert":
                hot = radial_mask(S, S * 0.5, cy, S * 0.12, S * 0.12, power=1.0)
                glow = Image.alpha_composite(
                    glow, alpha_layer(S, (255, 120, 105), hot, 0.32))
        elif state == "off":
            g = radial_mask(S, S * 0.5, S * 0.56, S * 0.42, S * 0.42, power=2.5)
            glow = alpha_layer(S, color, g, 0.06)
        glow.putalpha(ImageChops.multiply(glow.getchannel("A"), self._mask))
        return glow

    # -------------------------------------------------- 背景重建
    def set_background(self, bg_big: Image.Image):
        self._bg = bg_big
        self._build()

    def set_state(self, state: str, rebuild: bool = True):
        self.state = state
        self._glow = self._glows.get(state, self._glows["off"])
        if rebuild and self._bg is not None:
            self._build()

    def _build(self):
        if self._bg is None:
            return
        S = self.S
        # 背景必须 1:1 原比例：只取球体正后方 size×size 那块，
        # 再放大到 S 做超采样；不做球面缩放/折射（否则背景会被缩小）。
        cw, ch = self._bg.size
        side = min(cw, ch, self.size)
        x0 = max(0, (cw - side) // 2)
        y0 = max(0, (ch - side) // 2)
        cap = self._bg.crop((x0, y0, x0 + side, y0 + side))
        if cap.size != (S, S):
            cap = cap.resize((S, S), Image.LANCZOS)
        cap = ImageEnhance.Color(cap).enhance(1.30)
        cap = ImageEnhance.Contrast(cap).enhance(1.02)
        cap = ImageEnhance.Brightness(cap).enhance(1.04)
        out = cap.convert("RGBA")
        if self.SS >= 2:
            out = out.filter(ImageFilter.GaussianBlur(S * 0.010))
            out = out.filter(ImageFilter.UnsharpMask(radius=1.0, percent=25, threshold=4))
        else:
            out = out.filter(ImageFilter.GaussianBlur(0.3))
        out = Image.alpha_composite(out, self._overlay)
        out.putalpha(ImageChops.multiply(out.getchannel("A"), self._mask))
        self._base = out
        self._glow = self._glows[self.state]

    def frame(self, phase: float, press: float = 0.0) -> Image.Image:
        if self._base is None:
            return Image.new("RGBA", (self.size, self.size), (0, 0, 0, 0))
        S = self.S
        out = self._base
        if self.state in ("monitoring", "safe", "warn", "alert"):
            if self.state == "alert":
                k = 0.45 + 0.55 * (0.5 + 0.5 * math.sin(phase * math.tau * 2.0))
            else:
                k = 0.45 + 0.55 * (0.5 + 0.5 * math.sin(phase * math.tau))
            glow = self._glow
            a = np.asarray(glow.getchannel("A"), dtype=np.uint16)
            a = (a * k).astype(np.uint8)
            glow = glow.copy()
            glow.putalpha(Image.fromarray(a, "L"))
            out = Image.alpha_composite(out, glow)
            color = STATE_COLORS[self.state]
            ring = Image.new("RGBA", (S, S), (0, 0, 0, 0))
            rd = ImageDraw.Draw(ring)
            if self.state == "alert":
                rd.ellipse([S * 0.045, S * 0.045, S * 0.955, S * 0.955],
                           outline=color + (255,), width=max(3, int(S * 0.020)))
            elif self.state == "warn":
                rd.ellipse([S * 0.045, S * 0.045, S * 0.955, S * 0.955],
                           outline=color + (250,), width=max(3, int(S * 0.018)))
            elif self.state == "safe":
                rd.ellipse([S * 0.045, S * 0.045, S * 0.955, S * 0.955],
                           outline=color + (235,), width=max(3, int(S * 0.016)))
            else:
                rd.ellipse([S * 0.045, S * 0.045, S * 0.955, S * 0.955],
                           outline=color + (70,), width=max(1, int(S * 0.008)))
            start = (phase * 360.0) % 360.0
            end = start + (58 if self.state == "monitoring" else 360)
            rd.arc([S * 0.045, S * 0.045, S * 0.955, S * 0.955], start, end,
                   fill=color + (235,), width=max(2, int(S * 0.015)))
            ring = ring.filter(ImageFilter.GaussianBlur(S * 0.0035))
            out = Image.alpha_composite(out, ring)
        else:
            out = out.copy()
        if press > 0:
            out = Image.alpha_composite(out, alpha_layer(S, (255, 255, 255), 0.12, press))
            edge_dark = annulus_mask(S, 0.86, 1.0, 1.0)
            out = Image.alpha_composite(out, alpha_layer(S, (18, 24, 34), edge_dark, 0.16 * press))
        if S != self.size:
            return out.resize((self.size, self.size), Image.LANCZOS)
        return out


def render_ball(size: int, bg_big: Image.Image, state: str, phase: float,
                press: float = 0.0) -> Image.Image:
    r = BallRenderer(size)
    r.set_background(bg_big)
    r.set_state(state)
    return r.frame(phase, press)


def render_ball_shadow(size: int, ball_ratio: float = 0.533) -> Image.Image:
    """球体外投影（独立 click-through 窗口，避免挡住球外桌面）。

    ball_ratio = 球直径 / 投影窗口尺寸。阴影必须在窗口内衰减到 0，
    否则会被窗口边界切出一条硬边（看起来像方形暗块）。
    """
    S = size * SS
    m = Image.new("L", (S, S), 0)
    c = (S - 1) / 2
    r = S * ball_ratio * 0.48
    d = ImageDraw.Draw(m)
    d.ellipse([c - r, c - r * 0.96, c + r, c + r * 0.96], fill=255)
    m = m.filter(ImageFilter.GaussianBlur(S * ball_ratio * 0.055))
    a = m.point(lambda v: int(v * 0.13))
    out = Image.new("RGBA", (S, S), (10, 14, 22, 0))
    out.putalpha(a)
    return out.resize((size, size), Image.LANCZOS)


# ------------------------------------------------------------------ 菜单
MENU_ICON_PLAY = "play"
MENU_ICON_STOP = "stop"
MENU_ICON_MONITOR = "monitor"
MENU_ICON_EYE = "eye_off"
MENU_ICON_ALERT = "alert"


def _icon(dr: ImageDraw.ImageDraw, name: str, cx: float, cy: float, s: float,
          color: tuple[int, int, int, int]):
    if name == MENU_ICON_PLAY:
        dr.polygon([(cx - s * 0.34, cy - s * 0.5), (cx - s * 0.34, cy + s * 0.5),
                    (cx + s * 0.55, cy)], fill=color)
    elif name == MENU_ICON_STOP:
        dr.rounded_rectangle([cx - s * 0.42, cy - s * 0.42, cx + s * 0.42, cy + s * 0.42],
                             radius=s * 0.16, fill=color)
    elif name == MENU_ICON_MONITOR:
        w = s * 1.05
        h = s * 0.76
        dr.rounded_rectangle([cx - w / 2, cy - h / 2 - s * 0.1, cx + w / 2, cy + h / 2 - s * 0.1],
                             radius=s * 0.12, outline=color, width=max(1, int(s * 0.12)))
        dr.line([cx, cy + h / 2 - s * 0.1, cx, cy + h / 2 + s * 0.22], fill=color,
                width=max(1, int(s * 0.12)))
        dr.line([cx - s * 0.3, cy + h / 2 + s * 0.22, cx + s * 0.3, cy + h / 2 + s * 0.22],
                fill=color, width=max(1, int(s * 0.12)))
    elif name == MENU_ICON_EYE:
        dr.ellipse([cx - s * 0.55, cy - s * 0.3, cx + s * 0.55, cy + s * 0.3],
                   outline=color, width=max(1, int(s * 0.10)))
        dr.ellipse([cx - s * 0.14, cy - s * 0.14, cx + s * 0.14, cy + s * 0.14],
                   fill=color)
        dr.line([cx - s * 0.58, cy + s * 0.5, cx + s * 0.58, cy - s * 0.5],
                fill=color, width=max(1, int(s * 0.12)))
    elif name == MENU_ICON_ALERT:
        dr.ellipse([cx - s * 0.52, cy - s * 0.52, cx + s * 0.52, cy + s * 0.52],
                   fill=color)
        dr.rounded_rectangle([cx - s * 0.055, cy - s * 0.30, cx + s * 0.055, cy + s * 0.10],
                             radius=s * 0.06, fill=(255, 255, 255, 235))
        dr.ellipse([cx - s * 0.07, cy + s * 0.20, cx + s * 0.07, cy + s * 0.34],
                   fill=(255, 255, 255, 235))


def menu_geometry(scale: float, n_items: int, dev: bool = False):
    u = scale
    margin = round(18 * u)
    header = round(40 * u)
    row_h = round(46 * u)
    card_w = round(208 * u)
    card_h = header + row_h * n_items + round(8 * u) + (round(40 * u) if dev else 0)
    return card_w, card_h, margin, row_h, header


def menu_glass(card_w: int, card_h: int, margin: int, bg: Image.Image,
               scale: float) -> Image.Image:
    """磨砂卡片 + 投影 + 亮边（不含文字），可缓存。"""
    W = card_w + margin * 2
    H = card_h + margin * 2
    S = 2
    sw, sh = W * S, H * S
    base = bg.resize((sw, sh), Image.LANCZOS)
    base = ImageEnhance.Color(base).enhance(1.12)
    base = base.filter(ImageFilter.GaussianBlur(max(8, 18 * scale * S)))
    yy = np.mgrid[0:sh, 0:sw][0].astype(np.float32) / max(sh - 1, 1)
    a = 0.64 - 0.10 * yy
    base = Image.alpha_composite(base.convert("RGBA"),
                                 alpha_layer_rect(sw, sh, (255, 255, 255), a))

    canvas = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    sh_layer = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    sd = ImageDraw.Draw(sh_layer)
    x0, y0 = margin * S, margin * S
    sd.rounded_rectangle([x0, y0 + 7 * scale * S, x0 + card_w * S, y0 + card_h * S + 7 * scale * S],
                         radius=20 * scale * S, fill=(10, 14, 22, 78))
    sh_layer = sh_layer.filter(ImageFilter.GaussianBlur(10 * scale * S))
    canvas = Image.alpha_composite(canvas, sh_layer)

    mask = Image.new("L", (sw, sh), 0)
    md = ImageDraw.Draw(mask)
    md.rounded_rectangle([x0, y0, x0 + card_w * S, y0 + card_h * S],
                         radius=20 * scale * S, fill=255)
    card_rgba = base
    card_rgba.putalpha(ImageChops.multiply(card_rgba.getchannel("A"), mask))
    canvas = Image.alpha_composite(canvas, card_rgba)

    dr = ImageDraw.Draw(canvas)
    dr.rounded_rectangle([x0 + 1, y0 + 1, x0 + card_w * S - 1, y0 + card_h * S - 1],
                         radius=20 * scale * S, outline=(255, 255, 255, 165),
                         width=max(1, int(1.2 * S)))
    top = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    td = ImageDraw.Draw(top)
    td.rounded_rectangle([x0 + 2 * S, y0 + 2 * S, x0 + card_w * S - 2 * S, y0 + 26 * scale * S],
                         radius=18 * scale * S, fill=(255, 255, 255, 60))
    top = top.filter(ImageFilter.GaussianBlur(8 * scale * S))
    canvas = Image.alpha_composite(canvas, top)
    return canvas.resize((W, H), Image.LANCZOS)


def menu_content(card_w: int, card_h: int, margin: int, scale: float,
                 header: str, status: str, status_tone: tuple[int, int, int],
                 items: list[dict], hover: int, dev_items: list[dict] | None = None) -> Image.Image:
    W = card_w + margin * 2
    H = card_h + margin * 2
    S = 2
    canvas = Image.new("RGBA", (W * S, H * S), (0, 0, 0, 0))
    dr = ImageDraw.Draw(canvas)
    u = scale * S
    x0, y0 = margin * S, margin * S
    cw = card_w * S

    f_head = font(int(11 * u), bold=False)
    f_status = font(int(11 * u), bold=True)
    f_item = font(int(13.5 * u), bold=False)
    f_dev = font(int(11.5 * u), bold=False)
    ink = (28, 28, 30, 255)
    ink2 = (108, 108, 115, 255)

    px = x0 + 18 * u
    py = y0 + 14 * u
    dr.text((px, py), header, font=f_head, fill=ink2)
    stat_w = dr.textlength(status, font=f_status)
    dot_r = 3.2 * u
    sx = x0 + cw - 18 * u - stat_w
    dr.ellipse([sx - dot_r * 2.5, py + 5 * u - dot_r, sx - dot_r * 2.5 + dot_r * 2,
                py + 5 * u + dot_r], fill=status_tone + (255,))
    dr.text((sx, py), status, font=f_status, fill=ink)

    rows = list(items)
    row_y = y0 + (40 if not dev_items else 38) * u
    for i, it in enumerate(rows):
        ry = row_y + i * 46 * u
        if hover == i:
            dr.rounded_rectangle([x0 + 8 * u, ry + 3 * u, x0 + cw - 8 * u, ry + 43 * u],
                                 radius=12 * u, fill=(255, 255, 255, 150))
        tone = it.get("tone") or ink
        _icon(dr, it["icon"], x0 + 28 * u, ry + 23 * u, 16 * u, tone)
        dr.text((x0 + 48 * u, ry + 12 * u), it["label"], font=f_item, fill=ink)
        if i < len(rows) - 1:
            dr.line([x0 + 48 * u, ry + 46 * u, x0 + cw - 18 * u, ry + 46 * u],
                    fill=(60, 60, 67, 26), width=max(1, S))

    if dev_items:
        sep_y = row_y + len(rows) * 46 * u + 2 * u
        dr.line([x0 + 16 * u, sep_y, x0 + cw - 16 * u, sep_y],
                fill=(60, 60, 67, 30), width=max(1, S))
        for j, it in enumerate(dev_items):
            ry = sep_y + 4 * u + j * 36 * u
            idx = len(rows) + j
            if hover == idx:
                dr.rounded_rectangle([x0 + 8 * u, ry, x0 + cw - 8 * u, ry + 32 * u],
                                     radius=10 * u, fill=(255, 255, 255, 120))
            _icon(dr, it["icon"], x0 + 28 * u, ry + 15 * u, 12 * u,
                  (200, 60, 50, 235))
            dr.text((x0 + 48 * u, ry + 6 * u), it["label"], font=f_dev,
                    fill=(160, 60, 52, 230))
    return canvas.resize((W, H), Image.LANCZOS)


def alpha_layer_rect(w: int, h: int, color: tuple[int, int, int], alpha: np.ndarray | float):
    layer = Image.new("RGBA", (w, h), color + (0,))
    if isinstance(alpha, np.ndarray):
        a = np.clip(alpha, 0, 1) * 255
        layer.putalpha(Image.fromarray(a.astype(np.uint8), "L"))
    else:
        layer.putalpha(int(max(0.0, min(1.0, alpha)) * 255))
    return layer


# ------------------------------------------------------------------ 气泡
def render_toast(text: str, scale: float) -> Image.Image:
    S = 2
    f = font(int(12.5 * scale * S), bold=False)
    pad_x = int(15 * scale * S)
    h = int(40 * scale * S)
    probe = ImageDraw.Draw(Image.new("RGBA", (8, 8)))
    w = int(probe.textlength(text, font=f)) + pad_x * 2
    W, H = w + int(18 * scale * S) * 2, h + int(18 * scale * S) * 2
    canvas = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    # 阴影
    sh = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(sh)
    x0, y0 = int(18 * scale * S), int(18 * scale * S)
    d.rounded_rectangle([x0, y0 + 4 * S, x0 + w, y0 + h + 4 * S],
                        radius=h // 2, fill=(10, 14, 22, 80))
    sh = sh.filter(ImageFilter.GaussianBlur(7 * S))
    canvas = Image.alpha_composite(canvas, sh)
    # 玻璃
    card = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    cd = ImageDraw.Draw(card)
    cd.rounded_rectangle([x0, y0, x0 + w, y0 + h], radius=h // 2,
                         fill=(250, 251, 253, 238), outline=(255, 255, 255, 230),
                         width=max(1, S))
    canvas = Image.alpha_composite(canvas, card)
    d = ImageDraw.Draw(canvas)
    d.text((x0 + pad_x, y0 + (h - int(17 * scale * S)) / 2 - 2 * S), text,
           font=f, fill=(34, 36, 42, 255))
    return canvas.resize((W // S, H // S), Image.LANCZOS)
