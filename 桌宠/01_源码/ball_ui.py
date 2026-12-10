"""悬浮球 UI：玻璃球 + 投影 + 玻璃菜单 + 提示气泡。

对外只暴露 show/hide/set_monitoring/trigger_alert/toast，动作通过 on_action 回调，
这样预览壳和正式 DualGuard 壳可以共用同一份 UI。
"""
from __future__ import annotations

import ctypes
import threading
import time

from PIL import Image

import glass
import layered

IDC_HAND = layered.IDC_HAND

ACCENT = (50, 173, 230)
RED = (255, 59, 48)
GRAY = (142, 158, 182)
DARK = (28, 28, 30)


class BallUI:
    def __init__(self, scale: float, on_action, initial_pos=None,
                 on_pos_changed=None, dev_row: bool = False):
        self.scale = float(scale)
        self.on_action = on_action
        self.on_pos_changed = on_pos_changed
        self.dev_row = dev_row

        self.size = round(64 * self.scale)
        self.pad = max(2, round(1.5 * self.scale))
        self.win_size = self.size + self.pad * 2
        self.shadow_size = self.size + round(56 * self.scale)

        self.renderer = glass.BallRenderer(self.size, 2)
        self.fast_renderer = glass.BallRenderer(self.size, 1)
        self.monitoring = False
        self.risk = "low"
        self.source = "screen"
        self.alert = False
        self._alert_until = 0.0

        self.visible = False
        self._x = 0
        self._y = 0
        self._press = False
        self._dragging = False
        self._drag_origin = (0, 0)
        self._win_origin = (0, 0)
        self._last_bg = 0.0
        self._last_fast = 0.0
        self._last_render = 0.0
        self._timer_res = False
        self._drag_snap = None
        self._drag_snap_origin = (0, 0)
        self._bg_frozen = False
        self._t0 = time.monotonic()
        self._dirty = True

        self._menu_open = False
        self._menu_img: Image.Image | None = None
        self._menu_glass_img: Image.Image | None = None
        self._menu_content_img: Image.Image | None = None
        self._menu_hover = -1
        self._menu_anim_start = 0.0
        self._menu_animating = False
        self._menu_rows: list[tuple[int, int, int, int]] = []
        self._menu_card = (0, 0, 0, 0)
        self._menu_win = (0, 0)
        self._menu_dims = (0, 0)

        self._lbtn_prev = False
        self._toast_until = 0.0

        self.ball = layered.LayerWindow("DGBall", self.win_size, self.win_size,
                                        cursor=IDC_HAND, circle_region=False)
        self.ball.on_message = self._ball_msg
        self.shadow = layered.LayerWindow("DGBallShadow", self.shadow_size,
                                          self.shadow_size, click_through=True,
                                          circle_region=True)
        self.menu = layered.LayerWindow("DGBallMenu", 1, 1)
        self.menu.on_message = self._menu_msg
        self.toast_win = layered.LayerWindow("DGBallToast", 1, 1, click_through=True)

        self._shadow_img = glass.render_ball_shadow(
            self.shadow_size, self.size / self.shadow_size)
        self.shadow.set_image(self._shadow_img)

        self._bg = None
        if initial_pos:
            self._x, self._y = int(initial_pos[0]), int(initial_pos[1])
        else:
            self._default_pos()

        # 后台实时渲染线程：抓屏 + 重建都在这里，UI 线程只负责移动 + 贴图
        self._worker_lock = threading.Lock()
        self._worker_req = {"active": False, "cx": 0, "cy": 0,
                            "state": "off", "press": 0.0}
        self._worker_frame = None
        self._worker_seq = 0
        self._buf = None
        self._buf_time = 0.0
        self._last_apply = 0.0
        self._buf_renderer = glass.BallRenderer(self.size, 1)
        self._worker_run = True
        self._worker = threading.Thread(target=self._worker_loop, daemon=True)
        self._worker.start()

    # ------------------------------------------------------------ 实时渲染线程
    def _set_worker(self, **kw):
        with self._worker_lock:
            self._worker_req.update(kw)

    def _worker_loop(self):
        # 全质量 ss=2 渲染（约 4.5ms/帧）+ 96×96 实时抓屏（约 3ms），8ms 一帧。
        # 拖动和静止用同一套渲染，不会在拖动瞬间换质感。
        renderer = glass.BallRenderer(self.size, 2)
        while self._worker_run:
            with self._worker_lock:
                req = dict(self._worker_req)
            if not req.get("active") or self._bg_frozen:
                time.sleep(0.01)
                continue
            t0 = time.perf_counter()
            try:
                cx, cy = req["cx"], req["cy"]
                half = self.size // 2
                bg = glass.grab_rect(cx - half, cy - half, self.size, self.size)
                if renderer.state != req["state"]:
                    renderer.set_state(req["state"], rebuild=False)
                renderer.set_background(bg)
                phase = ((time.monotonic() - self._t0) % 2.6) / 2.6
                frame = renderer.frame(phase, req.get("press", 0.0))
            except Exception:
                time.sleep(0.01)
                continue
            self._worker_seq += 1
            self._worker_frame = (self._worker_seq, frame, cx, cy)
            spent = time.perf_counter() - t0
            time.sleep(max(0.001, 0.016 - spent))

    def _apply_worker_frame(self):
        now = time.monotonic()
        if now - self._last_apply < 0.008:
            return
        item = self._worker_frame
        if item is None:
            return
        self._worker_frame = None
        _, frame, cx, cy = item
        canvas = Image.new("RGBA", (self.win_size, self.win_size), (0, 0, 0, 0))
        canvas.paste(frame, (self.pad, self.pad), frame)
        self.ball.set_image(canvas,
                            x=cx - self.win_size // 2,
                            y=cy - self.win_size // 2)
        self._last_apply = now

    # ------------------------------------------------------------ 位置
    def _default_pos(self):
        l, t, r, b = layered.work_area()
        self._x = r - 48 * self.scale - self.win_size + self.pad
        self._y = t + (b - t) // 2 - self.win_size // 2

    def _clamp(self, x: int, y: int) -> tuple[int, int]:
        # 按目标点所在显示器取工作区，球才能被拖到副屏（原来只认主屏，拖过去就被夹回来）
        l, t, r, b = layered.work_area((x, y))
        x = max(l - self.pad, min(r - self.win_size + self.pad, x))
        y = max(t - self.pad, min(b - self.win_size + self.pad, y))
        return int(x), int(y)

    def _move_to(self, x: int, y: int, move_window: bool = True):
        self._x, self._y = self._clamp(x, y)
        if move_window:
            self.ball.move(self._x, self._y)
        # 投影窗口保持隐藏（留作静态可选，不参与拖动）
        self._set_worker(cx=self._x + self.win_size // 2,
                         cy=self._y + self.win_size // 2,
                         state=self._state_name(),
                         press=1.0 if self._press else 0.0)

    def center(self) -> tuple[int, int]:
        return self._x + self.win_size // 2, self._y + self.win_size // 2

    # ------------------------------------------------------------ 抓屏
    def _refresh_bg(self, fast: bool = False):
        if self._bg_frozen:
            return
        cx, cy = self.center()
        box = self.size
        self._bg = glass.grab_rect(cx - box // 2, cy - box // 2, box, box)
        target = self.fast_renderer if fast else self.renderer
        target.set_background(self._bg)
        if fast:
            self._last_fast = time.monotonic()
        else:
            self._last_bg = time.monotonic()
        self._dirty = True

    # ------------------------------------------------------------ 显隐
    def show(self, x=None, y=None):
        if x is not None and y is not None:
            self._x, self._y = self._clamp(int(x), int(y))
        elif not self.visible:
            self._default_pos()
        self._move_to(self._x, self._y)
        self._refresh_bg(fast=False)
        self.renderer.set_state(self._state_name())
        self.fast_renderer.set_state(self._state_name())
        self.ball.show()
        layered.user32.SetWindowPos(self.ball.hwnd, layered.HWND_TOPMOST, 0, 0, 0, 0,
                                    layered.SWP_NOMOVE | layered.SWP_NOSIZE | layered.SWP_NOACTIVATE)
        self.ball.start_timer(8)
        self.visible = True
        self._dirty = True
        self._render()
        self._set_worker(active=True, cx=self.center()[0], cy=self.center()[1],
                         state=self._state_name(), press=0.0)

    def hide(self):
        self.close_menu()
        self._set_worker(active=False)
        self._end_timer_res()
        self.toast_win.hide()
        self.ball.stop_timer()
        self.ball.hide()
        self.shadow.hide()
        self.visible = False

    # ------------------------------------------------------------ 状态
    def _state_name(self) -> str:
        if not self.monitoring:
            return "off"
        if self.risk == "high":
            return "alert"
        if self.risk == "grey":
            return "warn"
        return "safe"

    def set_monitoring(self, on: bool):
        self.monitoring = bool(on)
        self.alert = False
        self._alert_until = 0.0
        if not self.monitoring:
            self.risk = "low"
        state = self._state_name()
        self._set_worker(state=state)
        self.renderer.set_state(state)
        self.fast_renderer.set_state(state)
        self._dirty = True
        if self._menu_open:
            self._rebuild_menu_content()

    def set_source(self, src: str):
        src = "camera" if src == "camera" else "screen"
        if src == self.source:
            return
        self.source = src
        if self._menu_open:
            self._rebuild_menu_content()

    def set_risk(self, level: str):
        level = level if level in ("low", "grey", "high") else "low"
        if level == self.risk:
            return
        self.risk = level
        self.alert = level == "high"
        self._alert_until = 0.0
        if not self.monitoring:
            return
        state = self._state_name()
        self._set_worker(state=state)
        self.renderer.set_state(state)
        self.fast_renderer.set_state(state)
        self._dirty = True
        if self._menu_open:
            self._rebuild_menu_content()

    def trigger_alert(self, seconds: float = 6.0):
        if not self.monitoring:
            return
        self.alert = True
        self._alert_until = 0.0 if seconds <= 0 else time.monotonic() + seconds
        self._set_worker(state="alert")
        self.renderer.set_state("alert")
        self.fast_renderer.set_state("alert")
        self._dirty = True
        if self._menu_open:
            self._rebuild_menu_content()

    def clear_alert(self):
        if not self.alert:
            return
        self.alert = False
        self._alert_until = 0.0
        self._set_worker(state=self._state_name())
        self.renderer.set_state(self._state_name())
        self.fast_renderer.set_state(self._state_name())
        self._dirty = True
        if self._menu_open:
            self._rebuild_menu_content()

    def toast(self, text: str, seconds: float = 2.8):
        img = glass.render_toast(text, self.scale)
        w, h = img.size
        cx, _ = self.center()
        l, t, r, b = layered.work_area((self._x, self._y))
        x = max(l + 8, min(r - w - 8, cx - w // 2))
        y = self._y - h + round(6 * self.scale)
        if y < t + 8:
            y = self._y + self.win_size - round(2 * self.scale)
        self.toast_win.resize(w, h)
        self.toast_win.move(x, y)
        self.toast_win.set_image(img)
        self.toast_win.show()
        self._toast_until = time.monotonic() + seconds

    # ------------------------------------------------------------ 菜单
    def _menu_entries(self):
        items = [
            {"id": "toggle", "label": "停止监测" if self.monitoring else "开始监测",
             "icon": glass.MENU_ICON_STOP if self.monitoring else glass.MENU_ICON_PLAY,
             "tone": (ACCENT if self.monitoring else DARK) + (255,)},
            {"id": "source", "label": "检测来源：屏幕共享" if self.source == "screen" else "检测来源：摄像头",
             "icon": glass.MENU_ICON_MONITOR},
            {"id": "monitor", "label": "打开监控台", "icon": glass.MENU_ICON_MONITOR},
            {"id": "hide", "label": "隐藏悬浮球", "icon": glass.MENU_ICON_EYE},
        ]
        dev = []
        if self.dev_row:
            dev = [{"id": "alert", "label": "模拟高危提醒（预览）", "icon": glass.MENU_ICON_ALERT}]
        return items, dev

    def _status(self):
        if not self.monitoring:
            return "未监测", GRAY
        if self.risk == "high":
            return "疑似 AI", glass.STATE_COLORS["alert"]
        if self.risk == "grey":
            return "中风险", glass.STATE_COLORS["warn"]
        return "正常", glass.STATE_COLORS["safe"]

    def open_menu(self):
        if not self.visible:
            return
        items, dev = self._menu_entries()
        n = len(items)
        card_w, card_h, margin, row_h, header_h = glass.menu_geometry(
            self.scale, n, bool(dev))
        l, t, r, b = layered.work_area((self._x, self._y))
        bx, by = self._x, self._y
        card_x = bx - round(10 * self.scale) - card_w
        if card_x < l + 8:
            card_x = bx + self.win_size + round(10 * self.scale)
        card_x = max(l + 8, min(r - card_w - 8, card_x))
        card_y = by + self.win_size // 2 - card_h // 2
        card_y = max(t + 8, min(b - card_h - 8, card_y))
        wx, wy = card_x - margin, card_y - margin
        W, H = card_w + margin * 2, card_h + margin * 2

        bg = glass.grab_rect(wx, wy, W, H)
        self._menu_glass_img = glass.menu_glass(card_w, card_h, margin, bg, self.scale)
        content = glass.menu_content(card_w, card_h, margin, self.scale,
                                     "实时监测", self._status()[0], self._status()[1],
                                     items, -1, dev or None)
        self._menu_content_img = content
        self._menu_img = Image.alpha_composite(self._menu_glass_img, content)
        self._menu_card = (card_x, card_y, card_w, card_h)
        self._menu_win = (wx, wy)
        self._menu_dims = (W, H)
        self._menu_rows = []
        ry = card_y + round((40 if not dev else 38) * self.scale)
        for i in range(n):
            self._menu_rows.append((wx + margin, ry, card_x + card_w - round(8 * self.scale),
                                    ry + row_h))
            ry += row_h
        for j in range(len(dev)):
            ry += round(4 * self.scale)
            self._menu_rows.append((wx + margin, ry, card_x + card_w - round(8 * self.scale),
                                    ry + round(32 * self.scale)))
            ry += round(36 * self.scale)
        self._menu_hover = -1
        self.menu.resize(W, H)
        self.menu.move(wx, wy)
        self.menu.set_image(self._menu_img, alpha=0.0)
        self.menu.show()
        self._menu_anim_start = time.monotonic()
        self._menu_animating = True
        self._menu_open = True

    def close_menu(self):
        if not self._menu_open:
            return
        self.menu.hide()
        self._menu_open = False
        self._menu_animating = False
        self._menu_hover = -1
        self._menu_img = None

    def _rebuild_menu_content(self):
        if not self._menu_open or self._menu_glass_img is None:
            return
        items, dev = self._menu_entries()
        content = glass.menu_content(self._menu_card[2], self._menu_card[3],
                                     (self._menu_dims[0] - self._menu_card[2]) // 2,
                                     self.scale, "实时监测", self._status()[0],
                                     self._status()[1], items, self._menu_hover, dev or None)
        self._menu_content_img = content
        self._menu_img = Image.alpha_composite(self._menu_glass_img, content)
        self._paint_menu(1.0)

    def _menu_card_rect(self):
        if not self._menu_open:
            return (0, 0, 0, 0)
        x, y, w, h = self._menu_card
        return x, y, x + w, y + h

    def _inside_ball(self, x: int, y: int) -> bool:
        cx, cy = self.center()
        radius = self.size / 2
        return (x - cx) ** 2 + (y - cy) ** 2 <= radius * radius

    def _hit_row(self, x: int, y: int) -> int:
        cx0, cy0, cx1, cy1 = self._menu_card_rect()
        if not (cx0 <= x <= cx1 and cy0 <= y <= cy1):
            return -1
        for i, (x0, y0, x1, y1) in enumerate(self._menu_rows):
            if x0 <= x <= x1 and y0 <= y <= y1:
                return i
        return -1

    def _activate(self, idx: int):
        items, dev = self._menu_entries()
        if 0 <= idx < len(items):
            aid = items[idx]["id"]
        elif 0 <= idx - len(items) < len(dev):
            aid = dev[idx - len(items)]["id"]
        else:
            return
        self.close_menu()
        self.on_action(aid)

    # ------------------------------------------------------------ 消息
    def _ball_msg(self, hwnd, msg, wp, lp):
        if msg == layered.WM_TIMER:
            self._tick()
            return 0
        if msg == layered.WM_LBUTTONDOWN:
            self._press = True
            self._dragging = False
            self._drag_origin = layered.cursor_pos()
            self._win_origin = (self._x, self._y)
            layered.user32.SetCapture(hwnd)
            self._dirty = True
            return 0
        if msg == layered.WM_MOUSEMOVE:
            if self._press:
                cx, cy = layered.cursor_pos()
                dx, dy = cx - self._drag_origin[0], cy - self._drag_origin[1]
                if not self._dragging and (dx * dx + dy * dy) > (4 * self.scale) ** 2:
                    self._dragging = True
                    self.close_menu()
                    self._drag_snap = None
                    self._set_worker(active=True, cx=self.center()[0], cy=self.center()[1],
                                     state=self._state_name(), press=1.0)
                    self.ball.start_timer(8)
                if self._dragging:
                    # 位置只更新目标；窗口由后台全质量帧的 UpdateLayeredWindow 一起移动
                    self._move_to(self._win_origin[0] + dx, self._win_origin[1] + dy,
                                  move_window=False)
                    self._apply_worker_frame()
            return None
        if msg == layered.WM_LBUTTONUP:
            layered.user32.ReleaseCapture()
            was_drag = self._dragging
            self._press = False
            self._dragging = False
            if was_drag:
                self._set_worker(active=True, press=0.0)
                self._worker_frame = None
                self._snap()
                self._move_to(self._x, self._y, move_window=True)
                self._drag_snap = None
                self.ball.start_timer(16)
                self._refresh_bg(fast=False)
                self._save_pos()
            else:
                if self._menu_open:
                    self.close_menu()
                else:
                    self.open_menu()
            self._dirty = True
            return 0
        if msg == layered.WM_RBUTTONUP:
            if self._menu_open:
                self.close_menu()
            else:
                self.open_menu()
            return 0
        return None

    def _menu_msg(self, hwnd, msg, wp, lp):
        if msg == layered.WM_MOUSEMOVE:
            cx, cy = layered.cursor_pos()
            idx = self._hit_row(cx, cy)
            if idx != self._menu_hover:
                self._menu_hover = idx
                self._rebuild_menu_content()
            return None
        if msg == layered.WM_LBUTTONUP:
            cx, cy = layered.cursor_pos()
            idx = self._hit_row(cx, cy)
            if idx >= 0:
                self._activate(idx)
            return 0
        return None

    # ------------------------------------------------------------ 拖动
    def _snap(self):
        cx, cy = self.center()
        l, t, r, b = layered.work_area((cx, cy))
        if cx - l < round(70 * self.scale):
            x = l + round(12 * self.scale) - self.pad
        elif r - cx < round(70 * self.scale):
            x = r - round(12 * self.scale) - self.win_size + self.pad
        else:
            x = self._x
        y = max(t + 8, min(b - self.win_size - 8, self._y))
        self._move_to(x, y)

    def _save_pos(self):
        if self.on_pos_changed:
            try:
                self.on_pos_changed(self._x, self._y)
            except Exception:
                pass

    # ------------------------------------------------------------ 每帧
    def _paint_menu(self, alpha: float, dy: int = 0):
        wx, wy = self._menu_win
        self.menu.move(wx, wy + dy)
        if self._menu_img is not None:
            self.menu.set_image(self._menu_img, alpha=alpha)

    def _capture_region(self):
        """拖动开始时抓一块 900×900 快照（球体被 WDA 排除），
        拖动中只从快照裁 96×96，不再抓屏——零延迟、不会抓到球自己。"""
        try:
            sw, sh = glass.screen_size()
            r = max(320, min(900, sw, sh))
            cx, cy = self.center()
            x0 = max(0, min(sw - r, int(cx - r / 2)))
            y0 = max(0, min(sh - r, int(cy - r / 2)))
            self._drag_snap = glass.fast_grab(x0, y0, r, r)
            self._drag_snap_origin = (x0, y0)
        except Exception:
            self._drag_snap = None
            self._drag_snap_origin = (0, 0)
        self._fast_from_snapshot()

    def _snapshot_covers(self) -> bool:
        if self._drag_snap is None:
            return False
        ox, oy = self._drag_snap_origin
        rw, rh = self._drag_snap.size
        cx, cy = self.center()
        m = 90
        return (ox + m <= cx - self.size // 2 and cx + self.size // 2 <= ox + rw - m
                and oy + m <= cy - self.size // 2 and cy + self.size // 2 <= oy + rh - m)

    def _fast_from_snapshot(self):
        if self._drag_snap is None:
            return
        cx, cy = self.center()
        w = self.size
        ox, oy = self._drag_snap_origin
        crop = glass.crop_padded(self._drag_snap, int(cx - w / 2) - ox,
                                 int(cy - w / 2) - oy, w, w)
        self.fast_renderer.set_state(self._state_name())
        self.fast_renderer.set_background(crop)
        self._last_fast = time.monotonic()

    def _begin_timer_res(self):
        if not self._timer_res:
            try:
                ctypes.windll.winmm.timeBeginPeriod(1)
                self._timer_res = True
            except Exception:
                pass

    def _end_timer_res(self):
        if self._timer_res:
            try:
                ctypes.windll.winmm.timeEndPeriod(1)
            except Exception:
                pass
            self._timer_res = False
        self._drag_snap = None
        self._drag_snap_origin = (0, 0)

    def _render(self):
        if self._bg is None:
            return
        phase = ((time.monotonic() - self._t0) % 2.6) / 2.6
        target = self.renderer
        if self._dragging and self.fast_renderer._base is not None:
            target = self.fast_renderer
        ball = target.frame(phase, 1.0 if self._press else 0.0)
        canvas = Image.new("RGBA", (self.win_size, self.win_size), (0, 0, 0, 0))
        canvas.paste(ball, (self.pad, self.pad), ball)
        self.ball.set_image(canvas)
        self._dirty = False

    def _tick(self):
        now = time.monotonic()
        if self.alert and self._alert_until > 0 and now >= self._alert_until:
            self.alert = False
            self._set_worker(state=self._state_name())
            self.renderer.set_state(self._state_name())
            self.fast_renderer.set_state(self._state_name())
            self._dirty = True
            if self._menu_open:
                self._rebuild_menu_content()
        if self.visible:
            self._apply_worker_frame()
            self._last_render = now

        if self._menu_open:
            if self._menu_animating:
                p = min(1.0, (now - self._menu_anim_start) / 0.16)
                dy = int(round((1.0 - p) * 6 * self.scale))
                self._paint_menu(p, dy)
                if p >= 1.0:
                    self._menu_animating = False
                    self._paint_menu(1.0, 0)
            down = bool(layered.user32.GetAsyncKeyState(layered.VK_LBUTTON) & 0x8000)
            if down and not self._lbtn_prev:
                x, y = layered.cursor_pos()
                if not self._inside_ball(x, y) and self._hit_row(x, y) < 0:
                    self.close_menu()
            self._lbtn_prev = down

        if self.toast_win.visible and now > self._toast_until:
            self.toast_win.hide()

        if not self._bg_frozen:
            if self._dragging:
                self._apply_worker_frame()
            elif now - self._last_bg > 2.0:
                self._refresh_bg(fast=False)

    # ------------------------------------------------------------ QA
    def set_qa_capture(self, on: bool):
        self._bg_frozen = bool(on)
        for w in (self.ball, self.shadow, self.menu, self.toast_win):
            layered.set_capture_visible(w.hwnd, bool(on))

    def destroy(self):
        self._worker_run = False
        try:
            self._worker.join(timeout=0.3)
        except Exception:
            pass
        try:
            self.ball.stop_timer()
        except Exception:
            pass
        self._end_timer_res()
        for w in (self.menu, self.toast_win, self.shadow, self.ball):
            try:
                w.destroy()
            except Exception:
                pass
