#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""悬浮球状态宿主：把第三方交付的「桌宠」接到本项目后端的状态源上。

设计要点
--------
第三方包里 `ball_ui.py` / `glass.py` / `layered.py` 只依赖 ctypes + PIL + numpy，
不碰 WebView2，也不碰 pythonnet —— 所以**不必重新打包它的 DualGuard.exe**，
用本项目环境直接跑这三个模块即可，我们把状态灌进去。

它原本的状态来自自己的检测后端（占 8000、自己起 gui_backend）；那个形态与本项目
（后端已在 8000 跑、桌宠只做显示）冲突。本脚本只取"球"这一层：

    本后端 /api/pet/state  →  risk(level)  →  球色

球色语义（沿用交付包的约定，不改）：
    灰 = 未监测（无事件或事件已过期）
    绿 = 正常（low）
    黄 = 中风险（grey）
    红 = 疑似 AI（high，且触发一次 alert 抖动）

用法
----
    python tools/ball_state_host.py                # 用默认后端与默认 token
    python tools/ball_state_host.py --api http://127.0.0.1:8000 --token dev-token
    python tools/ball_state_host.py --dry-run      # 只打印状态映射，不弹窗

退出：右键球 → 隐藏悬浮球；或 Ctrl+C。
"""

from __future__ import annotations

import argparse
import atexit
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from single_instance import claim, release  # noqa: E402  (tools/ 同目录)
DEFAULT_BALL_DIR = ROOT.parent / "桌宠" / "01_源码"
POS_FILE = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "DualGuard" / "ball_pos.json"

# 前端页面有两种存在形态：
#   ① 桌面壳（Electron）已经开着 —— 这时"打开监控台"应该把那个窗口调到前台，
#      而不是另开一个浏览器去连 8011（打包后没有 8011，会开出一个错误页）；
#   ② 什么壳都没开 —— 才去起壳 exe，最后才退回浏览器（仅当 SHENYING_FRONTEND 显式给了地址）。
FRONTEND_URL = os.environ.get("SHENYING_FRONTEND", "").strip()
SHELL_EXE_CANDIDATES = (
    ROOT / "dist" / "ShenYingGuard" / "ShenYingGuard.exe",
    ROOT.parent / "界面" / "ui-shell" / "node_modules" / "electron" / "dist" / "electron.exe",
)
SHELL_TITLE_HINTS = ("DualGuard", "声影鉴真", "底层", "ShenYingGuard")
# 监控台 = 5号 的 Electron 壳，**不是** `程序\dist\ShenYingGuard` 那个 PySide 采集端
# （两者 exe 同名、标题都带"声影鉴真"，只能靠窗口类区分：Electron 是 Chrome_WidgetWin_1）。
SHELL_PROCESS_NAMES = ("electron.exe", "shenyingguard.exe", "shenyingpet.exe")
SHELL_WINDOW_CLASSES = ("Chrome_WidgetWin_1", "Electron")
# 交付包菜单 id → 本宿主的分支名。2026-12-10：「打开监控台」在 ball_ui 里叫 "monitor"，
# 宿主只认 "open"，点下去静默无反应。别名表在模块级，tools\test_ball_menu.py 会盯住它。
MENU_ALIASES = {"monitor": "open"}
# (exe, 额外参数, 工作目录)
# 优先用开发态 `electron .`：它读的是 ui-shell\web 里的**当前**页面，
# 而 `dist\ShenYingGuard-win32-x64` 是 12-07 打的包，里面的 resources\app 只有
# main.js/preload.js/package.json、**没有 web/**（打包时没跑 prepack），
# 打开就是一片空白窗口。
SHELL_LAUNCH = (
    (ROOT.parent / "界面" / "ui-shell" / "node_modules" / "electron" / "dist" / "electron.exe", (".",),
     ROOT.parent / "界面" / "ui-shell"),
    (ROOT.parent / "界面" / "ui-shell" / "dist" / "ShenYingGuard-win32-x64" / "ShenYingGuard.exe", (), None),
)
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
API_BASE = os.environ.get("SHENYING_API", "http://127.0.0.1:8000").rstrip("/")


def _window_process_name(hwnd: int) -> str:
    """窗口归属进程的 exe 文件名（小写）。取不到返回空串。"""
    try:
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return ""
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not h:
            return ""
        try:
            size = wintypes.DWORD(1024)
            buf = ctypes.create_unicode_buffer(1024)
            if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return os.path.basename(buf.value).lower()
        finally:
            kernel32.CloseHandle(h)
    except Exception:
        pass
    return ""


def _window_class(hwnd: int) -> str:
    try:
        import ctypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        buf = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, buf, 256)
        return buf.value or ""
    except Exception:
        return ""


def _find_shell_window() -> int:
    """枚举顶层窗口，找已开着的监控台壳。找不到返回 0。

    三重条件才认：窗口可见 + 标题像监控台 + 归属进程是 electron/ShenYingGuard。
    只看标题会误命中 `03-启动服务.bat` 的 cmd 控制台（标题同样带"声影鉴真"）。
    """
    try:
        import ctypes
        from ctypes import wintypes
    except Exception:
        return 0
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    found = {"hwnd": 0}

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _cb(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        n = user32.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        title = buf.value or ""
        if not any(h in title for h in SHELL_TITLE_HINTS):
            return True
        proc = _window_process_name(hwnd)
        cls = _window_class(hwnd)
        # 类名是硬判据：PySide 采集端的窗口类不是 Chrome_WidgetWin_1
        if cls not in SHELL_WINDOW_CLASSES:
            return True
        if proc and proc not in SHELL_PROCESS_NAMES:
            return True
        found["hwnd"] = int(hwnd)
        return False

    user32.EnumWindows(_cb, 0)
    return found["hwnd"]


def _window_title(hwnd: int) -> str:
    try:
        import ctypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        n = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        return buf.value or ""
    except Exception:
        return ""


def _focus_window(hwnd: int) -> bool:
    """把窗口恢复并调到前台。

    SetForegroundWindow 在"调用方不是前台进程"时会静默失败（返回 False），
    所以这里按可靠性从高到低试三种：SwitchToThisWindow（未公开但稳定）→
    最小化再恢复（拿回前台权）→ 普通 SetForegroundWindow。
    """
    try:
        import ctypes
    except Exception:
        return False
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    try:
        user32.ShowWindow(hwnd, 9)                    # SW_RESTORE
    except Exception:
        pass
    try:
        user32.SwitchToThisWindow(hwnd, True)
        if user32.GetForegroundWindow() == hwnd:
            return True
    except Exception:
        pass
    try:
        user32.ShowWindow(hwnd, 6)                    # SW_MINIMIZE
        user32.ShowWindow(hwnd, 9)                    # SW_RESTORE
        user32.BringWindowToTop(hwnd)
        if user32.SetForegroundWindow(hwnd):
            return True
    except Exception:
        pass
    try:
        return bool(user32.GetForegroundWindow() == hwnd)
    except Exception:
        return False


def _canon_action(aid: str) -> str:
    """把交付包菜单里的 id 映射成本宿主的分支名。

    交付包 `桌宠\01_源码\ball_ui.py:327` 给「打开监控台」这项的 id 是 "monitor"，
    而宿主历史分支写的是 "open" → 点下去落到 if/elif 链外，静默什么都不做
    （2026-12-10 主人报"没反应"）。别名表放模块级，`tools\test_ball_menu.py` 才测得到。
    """
    return MENU_ALIASES.get(aid, aid)


# 全局热键：球是 HWND_TOPMOST，但**独占全屏的游戏不参与合成**，球和菜单在屏幕上
# 看不见、点击也会落到游戏里（2026-12-10 实测）。留一个不依赖窗口可见的入口。
HOTKEY_ID = 0xB001
HOTKEY_MODS = 0x0001 | 0x0002 | 0x4000   # MOD_ALT | MOD_CONTROL | MOD_NOREPEAT
HOTKEY_VK = ord("D")                     # Ctrl+Alt+D
WM_HOTKEY = 0x0312


def _hotkey_loop(ball_holder: dict) -> None:
    """注册 Ctrl+Alt+D → 打开监控台，然后在这个线程里等 WM_HOTKEY。"""
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
    except Exception:  # noqa: BLE001
        return
    if not user32.RegisterHotKey(None, HOTKEY_ID, HOTKEY_MODS, HOTKEY_VK):
        err = ctypes.get_last_error()
        print(f"[hotkey] Ctrl+Alt+D 注册失败（err={err}，多半被别的程序占了），"
              f"全屏时请用监控台的「召唤桌宠」或先切出全屏", flush=True)
        return
    print("[hotkey] Ctrl+Alt+D = 打开监控台（全屏游戏里也有效）", flush=True)
    msg = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
            ball = ball_holder.get("ball")
            if ball is None:
                continue
            try:
                ball.toast(open_console(ball))
            except Exception as exc:  # noqa: BLE001
                try:
                    ball.toast(f"打不开监控台：{exc}")
                except Exception:  # noqa: BLE001
                    pass


def _start_hotkey(ball_holder: dict) -> None:
    threading.Thread(target=_hotkey_loop, args=(ball_holder,),
                     name="ball-hotkey", daemon=True).start()


def open_console(ball) -> str:
    """打开监控台：先聚焦已开的壳 → 没有就起壳 → 最后才退回浏览器。返回一句话说明。"""
    hwnd = _find_shell_window()
    if hwnd:
        _focus_window(hwnd)
        return "监控台已切到前台"

    # 没有在跑的壳：按候选路径起一个（打包的 Electron 壳优先）
    last = None
    for exe, extra, cwd in SHELL_LAUNCH:
        if not Path(exe).exists():
            continue
        env = dict(os.environ)
        env.pop("ELECTRON_RUN_AS_NODE", None)   # 历史坑：会让 Electron 变纯 Node
        env["SHENYING_API"] = API_BASE
        env.setdefault("SHENYING_URL", "")
        try:
            subprocess.Popen([str(exe), *extra], cwd=str(cwd or Path(exe).parent), env=env,
                             creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0)
            return "正在启动监控台…"
        except Exception as exc:
            last = exc
            continue

    if FRONTEND_URL:
        try:
            webbrowser.open(FRONTEND_URL)
            return "已用浏览器打开监控台"
        except Exception as exc:
            return f"打不开监控台：{exc}"
    return f"没找到监控台程序（{last}）" if last else "没找到监控台程序"

# ---------------------------------------------------------------- 危险话术自动联动
CAPTURE_API = os.environ.get("SHENYING_CAPTURE_API", "http://127.0.0.1:8770").rstrip("/")
AUTO_CONSOLE = os.environ.get("SHENYING_BALL_AUTO_CONSOLE", "1").strip() != "0"
AUTO_COOLDOWN_S = 60.0          # 同一次告警只联动一次，避免连珠炮抢焦点
# 会议窗口一个都没有时，允不允许退到播放器窗口（1号 12:50 拍板：默认允许，可关）
BALL_ALLOW_MEDIA = os.environ.get("SHENYING_BALL_ALLOW_MEDIA", "1").strip() != "0"
# 老服务端没有 kind 字段时的兜底白名单（与 capture_host.MEDIA_EXES 一致）
MEDIA_EXES = {"vlc.exe", "potplayermini64.exe", "potplayermini.exe", "mpc-hc64.exe",
              "mpc-be64.exe", "applicationframehost.exe", "microsoft.media.player.exe",
              "music.ui.exe", "video.ui.exe", "photos.exe"}
MEDIA_MIN_AREA = 480 * 270
MEDIA_NEG_WORDS = ("计算器", "calculator", "设置", "settings", "相机", "camera",
                  "画图", "paint", "照片", "photos", "邮件", "mail", "日历", "calendar",
                  "商店", "store", "天气", "weather", "时钟", "clock", "录音机",
                  "sound recorder", "地图", "maps", "记事本", "notepad",
                  "任务管理器", "task manager", "控制面板", "control panel")


def _looks_media(title: str) -> bool:
    """标题非空、且不是那些"不是播放器但挂在 ApplicationFrameHost 下"的 UWP。"""
    t = (title or "").strip().lower()
    if not t:
        return False
    return not any(n in t for n in MEDIA_NEG_WORDS)
MEETING_TITLE_HINTS = ("腾讯会议", "wemeet", "WeMeet", "Meeting")
MEETING_PROC_HINTS = ("wemeetapp", "wemeet")
_auto_last = {"t": 0.0, "rx": None}


def _http_json(url: str, data: dict | None = None, timeout: float = 4.0):
    import json as _json
    import urllib.error
    import urllib.request
    body = None
    headers = {}
    if data is not None:
        body = _json.dumps(data, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=headers,
                                 method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return _json.loads(r.read().decode("utf-8", "replace"))


def _capture_state() -> dict:
    try:
        return _http_json(CAPTURE_API + "/capture/state") or {}
    except Exception:  # noqa: BLE001 - 采集口没起不是致命错误
        return {}


def _window_kind(w: dict) -> str:
    """优先用服务端给的 kind；老版本没有 kind 时按标题/进程名兜底判一次。"""
    k = str(w.get("kind") or "").strip().lower()
    if k in ("meeting", "media", "other"):
        return k
    title = str(w.get("title") or "")
    exe = str(w.get("exe") or "").lower()
    if w.get("meeting"):
        return "meeting"
    if any(h.lower() in title.lower() for h in MEETING_TITLE_HINTS) or \
            any(p in exe for p in MEETING_PROC_HINTS):
        return "meeting"
    if (exe in MEDIA_EXES and title.strip() and _looks_media(title)
            and int(w.get("width") or 0) * int(w.get("height") or 0) >= MEDIA_MIN_AREA):
        return "media"
    return "other"


def _pick(wins: list[dict], kind: str) -> dict | None:
    cand = [w for w in wins if _window_kind(w) == kind]
    if not cand:
        return None
    cand.sort(key=lambda w: int(w.get("width") or 0) * int(w.get("height") or 0), reverse=True)
    return cand[0]


def _target_window() -> tuple[dict | None, bool]:
    """挑靶子：会议窗口优先；一个都没有、且允许 media 时才退到播放器。

    返回 (窗口, 是否播放器)。1号 12:50 的口径：不做"两个都有就挑大的"。
    """
    try:
        data = _http_json(CAPTURE_API + "/capture/windows")
    except Exception:  # noqa: BLE001
        return None, False
    wins = []
    own = ("DualGuard", "声影鉴真", "底层", "ShenYingGuard", "DGBall", "python")
    for w in (data or {}).get("windows") or []:
        title = str(w.get("title") or "")
        if not w.get("hwnd") or not title:
            continue
        if any(t in title for t in own):
            continue
        wins.append(w)

    win = _pick(wins, "meeting")
    if win:
        return win, False
    if not BALL_ALLOW_MEDIA:
        return None, False
    win = _pick(wins, "media")
    if win:
        return win, True
    return None, False


def _auto_react_work(ball, ev: dict) -> None:
    rule = str(ev.get("scam_rule") or "?")
    text = str(ev.get("scam_text") or ev.get("text") or "")[:40]
    print(f"[auto] 危险话术 rule={rule} 文本={text!r} → 唤起监控台", flush=True)
    msg = open_console(ball)
    print(f"[auto] {msg}", flush=True)

    st = _capture_state()
    if st.get("running"):
        ball.toast(f"话术告警（{rule}）：监控台已在采集中")
        print("[auto] 已经在采集，不再重复启动", flush=True)
        return

    win, is_media = _target_window()
    if not win:
        ball.toast(f"话术告警（{rule}）：{msg}；没找到会议/播放器窗口，请手动选")
        print("[auto] 没找到会议窗口，也没有可用的播放器窗口", flush=True)
        return

    label = str(win.get("title") or win.get("exe") or f"hwnd={win.get('hwnd')}")
    try:
        r = _http_json(CAPTURE_API + "/capture/start",
                       {"hwnd": int(win["hwnd"]), "title": label})
    except Exception as exc:  # noqa: BLE001
        ball.toast(f"话术告警（{rule}）：开始检测失败（{exc}）")
        print(f"[auto] /capture/start 失败：{exc}", flush=True)
        return
    ok = bool((r or {}).get("ok"))
    if ok:
        # 1号 要求：抓播放器时必须说清抓的是谁，现场有人问"它怎么知道抓哪儿"这就是答案
        ball.toast(f"话术告警（{rule}）：抓的是播放器窗口：{label}" if is_media
                   else f"话术告警（{rule}）：已开始检测「{label}」")
    else:
        ball.toast(f"话术告警（{rule}）：开始检测被拒（{r}）")
    print(f"[auto] /capture/start -> {r} kind={'media' if is_media else 'meeting'}", flush=True)


def _auto_react(ball, state: dict) -> None:
    """只在「alert + danger 话术」时联动，且 60 秒内只联动一次。"""
    if not AUTO_CONSOLE:
        return
    st = state or {}
    if str(st.get("status") or "") != "alert":
        return
    ev = st.get("evidence") or {}
    if str(ev.get("scam_level") or "").lower() != "danger":
        return
    # 同一条事件只联动一次：轮询是 0.7 秒一次，光靠冷却会一直打印/抖动
    rx = st.get("received_at") or st.get("ts")
    if rx and rx == _auto_last.get("rx"):
        return
    now = time.time()
    if now - float(_auto_last.get("t") or 0.0) < AUTO_COOLDOWN_S:
        print("[auto] 冷却中，跳过（60 秒内只联动一次）", flush=True)
        _auto_last["rx"] = rx
        return
    _auto_last["t"] = now
    _auto_last["rx"] = rx
    threading.Thread(target=_auto_react_work, args=(ball, ev), daemon=True).start()



POLL_S = 0.7          # 轮询间隔，与 Electron 版桌宠保持一致
STALE_GUARD_S = 60.0  # 后端虽然给 30/60 秒 stale，这里再兜一层


def _configure_stdout() -> None:
    """中文控制台（GBK/936）下打印 UTF-8 译文会花，按当前代码页转码。"""
    if os.environ.get("PYTHONIOENCODING"):
        return
    try:
        import ctypes
        cp = ctypes.windll.kernel32.GetConsoleOutputCP()
        enc = {936: "gbk", 65001: "utf-8"}.get(cp, "utf-8")
        sys.stdout.reconfigure(encoding=enc, errors="replace")
        sys.stderr.reconfigure(encoding=enc, errors="replace")
    except Exception:
        pass


# ---------------------------------------------------------------- 状态映射
def _sev(color: str) -> int:
    """球色档位排序：high(2) > grey(1) > low/空(0)。"""
    return 2 if color == "high" else (1 if color == "grey" else 0)


def map_state(state: dict) -> tuple[bool, str, str | None]:
    """把 /api/pet/state 映射成 (是否监测中, 球色, 要弹的气泡文案)。

    球色只有 low / grey / high 三档（第三方包的限制），所以：
      alert+danger → high（红）
      alert+其余   → grey（黄）
      error        → grey（黄，引擎不可用不是"正常"）
      其余         → low（绿）
    未监测（无事件 / 已过期）→ 灰，由 monitoring=False 表达。

    2026-12-13 16:0x（2号）：人脸轴单向联动 —— /api/pet/state 带 face_level 时，
      face high → 球红 + 气泡「监控画面检出可疑人脸」，face grey → 球黄。
      与语音告警是两条独立链路，这里取"更严重的一档"，不互相顶掉。
    """
    if not state:
        return False, "low", None

    # 人脸轴结论（实时监控判定卡）：high→红、grey→黄，空=没有活跃人脸会话。
    face = str(state.get("face_level") or "")
    face_color = "high" if face == "high" else ("grey" if face == "grey" else "")
    # 人脸报红时弹一句（和语音告警的气泡行为一致）；grey 只改色不弹字。
    face_msg = "监控画面检出可疑人脸" if face_color == "high" else None

    stale = bool(state.get("stale"))
    age = state.get("age_s")
    try:
        age = float(age) if age is not None else None
    except (TypeError, ValueError):
        age = None

    if stale or (age is not None and age > STALE_GUARD_S):
        # 语音侧没在听/过期：球是否还监测，只看人脸轴有没有结论。
        if face_color:
            return True, face_color, face_msg
        return False, "low", None

    status = str(state.get("status") or "idle")
    level = str(state.get("message_level") or "info")
    message = state.get("message")
    # 去重去的是气泡，不是球的状态：桌宠在气泡预算用完时发 `bubble=false`，
    # 这一条仍然要改颜色（球保持红/黄），只是别再弹一次字。
    if state.get("bubble") is False:
        message = None

    if status == "idle":
        if face_color:
            return True, face_color, face_msg
        return False, "low", None

    if status == "alert":
        risk = "high" if level == "danger" else "grey"
        if _sev(face_color) > _sev(risk):
            risk = face_color
        return True, risk, (face_msg or message)

    if status == "error":
        risk = "grey"
        if _sev(face_color) > _sev(risk):
            risk = face_color
        return True, risk, (face_msg or message)

    # listening / thinking / educate
    risk = face_color or "low"
    return True, risk, (face_msg or message)


# ---------------------------------------------------------------- 录屏可见性
def _set_capture_affinity(layered_mod, window) -> None:
    """把窗口的显示亲和度设回 WDA_NONE（允许被录屏/截图捕获）。"""
    hwnd = getattr(window, "hwnd", None) if window is not None else None
    if not hwnd:
        return
    try:
        layered_mod.user32.SetWindowDisplayAffinity(hwnd, 0)  # WDA_NONE
    except Exception:
        pass


# ---------------------------------------------------------------- 自绘提示条
class OwnToast:
    """自己开一个分层窗口显示提示条。

    交付包的 `BallUI.toast()` 在本机实测**窗口属性全部正常（rect/visible/layered 都对）
    但屏幕上什么都不出现**，所以这里不再依赖它：改用同一个 `layered.LayerWindow`
    自己建窗口、自己贴 `glass.render_toast()` 画出来的图。球的窗口是好的，说明
    底层没问题，只是 toast_win 那条路径在这台机器上不显示。
    """

    def __init__(self, layered_mod, glass_mod, scale: float):
        self.layered = layered_mod
        self.glass = glass_mod
        self.scale = scale
        self.win = None
        self.hide_at = 0.0

    def _ensure(self, w: int, h: int):
        if self.win is not None:
            return
        self.win = self.layered.LayerWindow("DGBallToastX", w, h, click_through=True)
        self.layered.user32.SetWindowDisplayAffinity(self.win.hwnd, 0)  # 允许录屏

        orig = self.win.on_message

        def _msg(hwnd, msg, wp, lp):
            if msg == 0x0113:  # WM_TIMER
                if self.hide_at and time.monotonic() >= self.hide_at:
                    self.win.hide()
                    self.hide_at = 0.0
                    self.layered.user32.KillTimer(self.win.hwnd, 1)
                return 0
            return orig(hwnd, msg, wp, lp) if orig else None

        self.win.on_message = _msg

    def show(self, text: str, anchor: tuple[int, int], seconds: float = 3.0) -> None:
        img = self.glass.render_toast(text, self.scale)
        w, h = img.size
        self._ensure(w, h)
        l, t, r, b = self.layered.work_area()
        x = max(l + 8, min(r - w - 8, anchor[0] - w // 2))
        y = max(t + 8, anchor[1] - h - round(8 * self.scale))
        self.win.resize(w, h)
        self.win.move(x, y)
        self.win.set_image(img)
        self.win.show()
        # 球自己在 show() 之后会显式 SetWindowPos(HWND_TOPMOST)，toast 也照做一次：
        # WS_EX_TOPMOST 只在创建时给不够，DWM 需要这次调用才会把它合成到上层。
        try:
            self.layered.user32.SetWindowPos(
                self.win.hwnd, self.layered.HWND_TOPMOST, 0, 0, 0, 0,
                self.layered.SWP_NOMOVE | self.layered.SWP_NOSIZE | self.layered.SWP_NOACTIVATE)
        except Exception:
            pass
        # 只贴一次图时 DWM 有时不合成（球的窗口是每 8ms 刷新才稳的），
        # 这里补几次，代价可忽略。
        for _ in range(3):
            time.sleep(0.04)
            try:
                self.win.set_image(img)
            except Exception:
                break
        self.hide_at = time.monotonic() + seconds
        self.layered.user32.SetTimer(self.win.hwnd, 1, 120, None)


# ---------------------------------------------------------------- 后端轮询
class StatePoller(threading.Thread):
    def __init__(self, api: str, token: str, on_state):
        super().__init__(daemon=True)
        self.api = api.rstrip("/")
        self.token = token
        self.on_state = on_state
        self.stop_flag = threading.Event()
        self.last_message = None
        self.last_status = None

    def _get(self) -> dict | None:
        req = urllib.request.Request(self.api + "/api/pet/state")
        if self.token:
            req.add_header("Authorization", "Bearer " + self.token)
        try:
            with urllib.request.urlopen(req, timeout=max(1.0, POLL_S * 2)) as r:
                return json.loads(r.read().decode("utf-8"))
        except (urllib.error.URLError, urllib.error.HTTPError, OSError, ValueError):
            # 后端不在（或鉴权失败）就当"未监测"，不弹窗、不报警——球自己变灰即可
            return None

    def run(self) -> None:
        while not self.stop_flag.is_set():
            state = self._get()
            monitoring, risk, message = map_state(state or {})
            status = (state or {}).get("status")
            changed = (monitoring, risk, status) != getattr(self, "_last", None)
            self._last = (monitoring, risk, status)
            try:
                self.on_state(monitoring, risk, message, changed, state or {})
            except Exception as exc:  # UI 已销毁等情况，不要让轮询线程炸掉
                # 但也不能静默：第一次出错必须喊出来，否则会变成"看不出为什么没反应"
                if not getattr(self, "_warned", False):
                    self._warned = True
                    sys.stderr.write(f"[warn] on_state 出错（只报一次）：{exc!r}\n")
                    sys.stderr.flush()
            self.stop_flag.wait(POLL_S)

    def stop(self) -> None:
        self.stop_flag.set()


SETTINGS_POLL_S = 3.0


def read_settings(api: str, token: str, timeout: float = 2.0) -> dict:
    """读 /api/pet/settings（桌宠管理页「保存」写的就是它）。读不到就当空。"""
    req = urllib.request.Request(api.rstrip("/") + "/api/pet/settings")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            obj = json.loads(r.read().decode("utf-8"))
            return obj if isinstance(obj, dict) else {}
    except (urllib.error.URLError, urllib.error.HTTPError, OSError, ValueError):
        return {}


class SettingsPoller(threading.Thread):
    """盯着球径设置。

    设置由后端存盘、球是另一个进程：没有这条轮询，"保存"只等于写了个文件，
    界面上不会有任何反应（用户 12-19 报的就是这个）。
    """

    def __init__(self, api: str, token: str, on_scale):
        super().__init__(daemon=True)
        self.api = api
        self.token = token
        self.on_scale = on_scale
        self.stop_flag = threading.Event()
        self.last: float | None = None

    def run(self) -> None:
        while not self.stop_flag.is_set():
            v = read_settings(self.api, self.token, timeout=max(1.0, SETTINGS_POLL_S)).get("ball_scale")
            if isinstance(v, (int, float)) and float(v) != self.last:
                self.last = float(v)
                try:
                    self.on_scale(float(v))
                except Exception as exc:  # noqa: BLE001
                    sys.stderr.write(f"[warn] 球径设置应用失败：{exc!r}\n")
                    sys.stderr.flush()
            self.stop_flag.wait(SETTINGS_POLL_S)

    def stop(self) -> None:
        self.stop_flag.set()


BALL_HEAL_S = 6.0


class BlankWatch(threading.Thread):
    """盯着球有没有"还在、但没画面"。

    2026-12-09 14:28 实测到：球 13:55 起、14:28 抓自己那块屏幕时像素 std 只有 7.5，
    窗口 `IsWindowVisible=True`、`GetWindowDisplayAffinity=0`（没被排除抓取），就是
    什么都没画。重启进程能恢复，但演练/长时间演示没人会盯着重启。

    策略：每 20 秒抓一次自己那块屏幕——
      std < 3  → 先 `ShowWindow + SetWindowPos(HWND_TOPMOST) + RedrawWindow` 救一次；
      再抓还是空 → PostMessage 让 UI 线程重建球（跟改球径走同一条路径）。
    连续救不回来只打一次警告，别每 20 秒刷屏。
    """

    def __init__(self, hwnd_getter, heal, rebuild, interval: float = BALL_HEAL_S,
                 is_hidden=None):
        super().__init__(daemon=True)
        self.hwnd_getter = hwnd_getter
        self.heal = heal
        self.rebuild = rebuild
        # 2026-12-11：用户点「隐藏悬浮球」后球过几秒又蹦出来，就是这里救回来的——
        # 隐藏之后那块屏幕抓到的只是桌面壁纸（std 常常 <10），被判成"球白了"，
        # 于是 ShowWindow 又把它显示出来。隐藏状态必须让自愈彻底闭嘴。
        self.is_hidden = is_hidden
        self.interval = interval
        self.stop_flag = threading.Event()
        self.warned = False
        self.grab_fails = 0

    def run(self) -> None:
        import ctypes
        import ctypes.wintypes
        import numpy as np
        from PIL import ImageGrab

        while not self.stop_flag.is_set():
            self.stop_flag.wait(self.interval)
            if self.stop_flag.is_set():
                return
            try:
                if self.is_hidden and self.is_hidden():
                    self.warned = False
                    self.grab_fails = 0
                    continue
                hwnd = int(self.hwnd_getter() or 0)
                if not hwnd:
                    continue
                r = ctypes.wintypes.RECT()
                ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(r))
                if r.right - r.left < 8 or r.bottom - r.top < 8:
                    continue
                im = ImageGrab.grab(bbox=(r.left, r.top, r.right, r.bottom)).convert("RGB")
                if float(np.asarray(im).astype("int16").std()) >= 10.0:
                    self.warned = False
                    self.grab_fails = 0
                    continue
                print("[ball] 球没画面了，先强制重绘一次")
                self.heal(hwnd)
                time.sleep(0.4)
                im = ImageGrab.grab(bbox=(r.left, r.top, r.right, r.bottom)).convert("RGB")
                if float(np.asarray(im).astype("int16").std()) >= 10.0:
                    print("[ball] 重绘已恢复")
                    self.warned = False
                    continue
                print("[ball] 重绘无效，重建球")
                self.rebuild()
                time.sleep(1.0)
                im = ImageGrab.grab(bbox=(r.left, r.top, r.right, r.bottom)).convert("RGB")
                if float(np.asarray(im).astype("int16").std()) >= 10.0:
                    print("[ball] 重建后恢复")
                    self.warned = False
                elif not self.warned:
                    self.warned = True
                    print("[ball][warn] 重建后仍然没有画面，请手动重启 ball_state_host")
            except Exception as exc:  # noqa: BLE001 - 自愈不该把主循环带走
                # 抓不到屏幕（锁屏 / 保护窗口 / BitBlt 被拒）时**不能直接跳过**：
                # 12-10 21:20 现场就是"球已经白了 + 日志只有这一行 warn + 一直白到手动重启"。
                # 无法判断就盲救，按次数升级，间隔仍是 self.interval（20s）。
                self.grab_fails += 1
                try:
                    if self.grab_fails >= 3:
                        print(f"[ball] 抓不到画面×{self.grab_fails}，重建球")
                        self.rebuild()
                    else:
                        print(f"[ball] 抓不到画面×{self.grab_fails}，盲救重绘一次")
                        hwnd0 = int(self.hwnd_getter() or 0)
                        if hwnd0:
                            self.heal(hwnd0)
                except Exception:  # noqa: BLE001 盲救失败也只记账
                    pass
                if not self.warned:
                    self.warned = True
                    sys.stderr.write(f"[warn] 空白自愈抓不到画面，改盲救：{exc!r}\n")
                    sys.stderr.flush()

    def stop(self) -> None:
        self.stop_flag.set()
def load_pos() -> tuple[int, int] | None:
    try:
        # 交付包与 PowerShell 写出来的文件都可能带 UTF-8 BOM，用 utf-8-sig 一起吃
        d = json.loads(POS_FILE.read_text(encoding="utf-8-sig"))
        return int(d["x"]), int(d["y"])
    except Exception:
        return None


def save_pos(x: int, y: int) -> None:
    try:
        POS_FILE.parent.mkdir(parents=True, exist_ok=True)
        POS_FILE.write_text(json.dumps({"x": int(x), "y": int(y)}, ensure_ascii=False),
                            encoding="utf-8")
    except Exception:
        pass


def main(argv: list[str] | None = None) -> int:
    _configure_stdout()
    ap = argparse.ArgumentParser(description="悬浮球状态宿主（接本项目 /api/pet/state）")
    ap.add_argument("--api", default=os.environ.get("SHENYING_API", "http://127.0.0.1:8000"))
    ap.add_argument("--token", default=os.environ.get("SHENYING_TOKEN")
                    or os.environ.get("SHENYING_API_KEY") or "dev-token")
    ap.add_argument("--ball-dir", default=str(DEFAULT_BALL_DIR))
    ap.add_argument("--scale", type=float, default=float(os.environ.get("BALL_SCALE", "0.875")),
                    help="球体缩放倍数（相对系统 DPI）。0.875 = 56px（5号 12-08 拍板的默认档），"
                         "0.75 = 48px，1.0 = 交付包原始 64px")
    ap.add_argument("--no-capture-exclude", action="store_true",
                    help="允许被录屏捕获（默认允许）。交付包用 WDA_EXCLUDEFROMCAPTURE 让球对录屏隐形，"
                         "演示要录像时必须关掉它")
    ap.add_argument("--dry-run", action="store_true", help="只打印状态映射，不弹窗")
    ap.add_argument("--own-toast", action="store_true",
                    help="用宿主的自绘提示条代替交付包的 ball.toast()（默认不用，仅在球包气泡又坏时兜底）")
    args = ap.parse_args(argv)

    # 2026-12-09：单实例闸。launch_all 用 out\*.pid 记账，但手工起的实例以前不写 pid，
    # 于是它会再起一份 —— 实测桌面上同时出现过两颗球（一颗在旧位置、一颗新的），
    # 看起来像"球跑掉了"，其实是两份进程各画各的。
    _ok, _other = claim("ball")
    if not _ok:
        print(f"[ball] 已经有一份在跑（pid={_other}），本进程退出", flush=True)
        return 3
    atexit.register(lambda: release("ball"))

    ball_dir = Path(args.ball_dir)
    if not (ball_dir / "ball_ui.py").exists():
        print(f"[FAIL] 找不到悬浮球源码：{ball_dir}", file=sys.stderr)
        return 2
    sys.path.insert(0, str(ball_dir))

    if args.dry_run:
        poller = StatePoller(args.api, args.token, lambda *a: None)
        state = poller._get()
        monitoring, risk, message = map_state(state or {})
        print(f"state      = {json.dumps(state, ensure_ascii=False)[:300]}")
        print(f"monitoring = {monitoring}")
        print(f"risk       = {risk}")
        print(f"message    = {message}")
        return 0

    import ball_ui  # noqa: E402  第三方模块，必须在 sys.path 之后导入
    import layered  # noqa: E402

    try:
        layered.set_environment(layered.dpi_scale())
    except Exception:
        pass

    # 球体尺寸：交付包是 round(64 * scale)，scale 传系统 DPI。这里再乘一个倍数，
    # 让球可以比交付包更小（用户反馈"太大"），同时保留 DPI 跟着缩放。
    # 设置页存下来的 ball_scale 优先于命令行（页面上点了 64px，重启后还得是 64px）。
    want_base = read_settings(args.api, args.token).get("ball_scale")
    base_scale = float(want_base) if isinstance(want_base, (int, float)) else float(args.scale)
    ball_scale = max(0.4, min(2.0, base_scale)) * layered.dpi_scale()

    app_state = {"running": True}
    ball_holder: dict = {}
    # 球被"隐藏悬浮球"藏起来之后，得有条路把它召回：监控台的「召唤桌宠」会 POST 一条
    # /api/pet/event，轮询看到 received_at 变新就重新 show 一次（见 _apply_pending）。
    ui = {"hidden": False, "last_rx": None, "pos": None,
          "want_scale": None, "cur_scale": ball_scale}

    def on_action(aid: str) -> None:
        ball = ball_holder.get("ball")
        if ball is None:
            return
        aid = _canon_action(aid)
        if aid == "hide":
            # 交付包的菜单只有"隐藏"，没有"显示"入口：藏了之后球就没有任何可点的东西，
            # 只能靠外部事件召回。记下位置与标记，等下一次事件或召唤把它捞回来。
            ui["pos"] = load_pos() or ball.center()
            ui["hidden"] = True
            ui["hidden_at"] = time.monotonic()
            ball.hide()
            print("[ball] 已隐藏（只有监控台「召唤桌宠」能把它叫回来；Ctrl+Alt+D 只负责打开监控台）", flush=True)
        elif aid == "toggle":
            # 本项目的"监测"由后端与会议检测决定，球侧只做视觉开关，避免与后端打架
            ball.set_monitoring(not ball.monitoring)
            ball.toast("监测已开启" if ball.monitoring else "监测已关闭")
        elif aid == "source":
            new = "camera" if ball.source == "screen" else "screen"
            ball.set_source(new)
            ball.toast("来源：" + ("摄像头" if new == "camera" else "屏幕共享"))
        elif aid == "open":
            try:
                ball.toast(open_console(ball))
            except Exception as exc:
                ball.toast(f"打不开监控台：{exc}")
        else:
            ball.toast(f"未处理的菜单：{aid}")

    ball = ball_ui.BallUI(
        ball_scale,
        on_action,
        initial_pos=load_pos(),
        on_pos_changed=save_pos,
    )
    ball_holder["saved_pos"] = load_pos()
    ball_holder["ball"] = ball
    # 注意：交付包 BallUI.show() 在 visible=False 时会无条件调 _default_pos()，
    # 把构造时传的 initial_pos 覆盖掉 —— 所以想恢复上次位置必须显式传给 show()。
    saved = ball_holder.pop("saved_pos", None)
    if saved:
        ball.show(saved[0], saved[1])
    else:
        ball.show()

    # 全屏游戏盖住球时，还有一个不依赖窗口可见的入口（连球被"隐藏悬浮球"藏了也能用）
    _start_hotkey(ball_holder)

    # 自测钩子：`BALL_SELFTEST_ACTION=monitor` 起进程 → 启动后立刻按菜单 id 走一遍 on_action。
    # 鼠标那一段要靠人点（合成消息会被球按真实鼠标位置命中，不认 lParam），
    # 所以把"菜单 id → 分支"这段做成可自动验证的。
    _selftest = os.environ.get("BALL_SELFTEST_ACTION")
    if _selftest:
        def _run_selftest() -> None:
            time.sleep(0.8)
            print(f"[selftest] on_action({_selftest!r}) -> {_canon_action(_selftest)!r}", flush=True)
            try:
                on_action(_selftest)
            except Exception as exc:  # noqa: BLE001
                print(f"[selftest] 抛错：{exc!r}", flush=True)
        threading.Thread(target=_run_selftest, name="ball-selftest", daemon=True).start()

    # 交付包的四个分层窗口都调了 SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)，
    # 人类看得见、录屏/截图看不见（这也是我一开始以为"球没渲染出来"的原因）。
    # 演示要录像，所以默认把它关掉。
    if not args.no_capture_exclude:
        for attr in ("ball", "shadow", "menu", "toast_win"):
            _set_capture_affinity(layered, getattr(ball, attr, None))
    allow_capture = not args.no_capture_exclude

    # ↓ 关键：把"允许被捕获"和"背景冻结"绑在一起。
    # 球是玻璃球，每帧都会抓它身后的屏幕来折射。一旦允许捕获，它就会把**自己**
    # 也抓进背景 → 越折射越亮 → 球整体发白（用户看到的"球会发白"）。
    # 交付包自己留了 QA 入口 set_qa_capture(True)：冻结背景 + 打开捕获可见，
    # 正好是演示要的组合（能录像、也不再自我折射）。
    if allow_capture and hasattr(ball, "set_qa_capture"):
        ball.set_qa_capture(True)
        print("[ball] 已启用录屏可见 + 背景冻结（避免球把自己折射成白色）")

    # 2026-12-09 12:30 又踩一次"球看不见"：进程活着、DGBall 窗口 IsWindowVisible=True、
    # rect 也对，但整块区域像素方差 <3（等于什么都没画）。根因是启动方式——
    # 用 `Start-Process -WindowStyle Hidden` 拉起时 STARTUPINFO 带 SW_HIDE，分层窗口
    # 建出来就不再重绘，于是"窗口在、画面是空的"。
    # 这里加一道自检：抓自己那块屏，若是一张平图就强制按正常方式显示 + 重绘一次。
    def _hwnd_of(obj) -> int:
        if obj is None:
            return 0
        for name in ("hwnd", "hWnd", "_hwnd"):
            h = getattr(obj, name, None)
            if h:
                return int(h)
        win = getattr(obj, "win", None)
        return int(getattr(win, "hwnd", 0) or 0) if win is not None else 0

    def _blank(hwnd: int) -> bool:
        import ctypes
        import ctypes.wintypes as wt
        import numpy as np
        from PIL import ImageGrab
        r = wt.RECT()
        ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(r))
        im = ImageGrab.grab(bbox=(r.left, r.top, r.right, r.bottom)).convert("RGB")
        return float(np.asarray(im).astype("int16").std()) < 3.0

    check_hwnd = _hwnd_of(getattr(ball, "ball", None)) or _hwnd_of(ball)
    if check_hwnd:
        try:
            if _blank(check_hwnd):
                import ctypes
                u = ctypes.windll.user32
                u.ShowWindow(check_hwnd, 1)          # SW_SHOWNORMAL
                u.SetWindowPos(check_hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0040)
                u.RedrawWindow(check_hwnd, None, None, 0x0001 | 0x0004 | 0x0100)
                time.sleep(0.3)
                if _blank(check_hwnd):
                    print("[ball][warn] 球窗口仍然没有画面；若你是用 -WindowStyle Hidden 启动的，"
                          "请改成普通方式重启（GUI/分层窗口不能被 SW_HIDE 拉起）")
                else:
                    print("[ball] 检测到窗口空白，已强制重绘恢复显示")
        except Exception as exc:  # noqa: BLE001 - 自检失败不该挡住球的显示
            print(f"[ball][warn] 显示自检跳过：{exc!r}")

    # 轮询线程不是 UI 线程：跨线程直接调 UpdateLayeredWindow 会静默失败
    # （实测球色能变、气泡永远不出来）。所以状态先入队，再 PostMessage 交回
    # 球窗口自己的消息循环去应用。
    WM_APP_APPLY = 0x8000 + 1
    WM_APP_REBUILD = 0x8000 + 2
    WM_APP_REPAINT = 0x8000 + 3
    pending: list = []
    pending_lock = threading.Lock()
    last = {"message": None, "risk": None, "monitoring": True}
    import glass  # noqa: E402  第三方模块
    toast = OwnToast(layered, glass, ball_scale)

    def _apply_pending() -> None:
        with pending_lock:
            items = pending[:]
            pending.clear()
        for monitoring, risk, message, summon, rx, speak in items:
            if summon and ui["hidden"]:
                # 先 show 再改状态：否则 set_risk/trigger_alert 打在隐藏窗口上，召回后是旧颜色
                try:
                    pos = ui["pos"] or load_pos()
                    if pos:
                        ball.show(int(pos[0]), int(pos[1]))
                    else:
                        ball.show()
                    ui["hidden"] = False
                    print("[ball] 已召回（收到新事件）")
                except Exception as exc:  # noqa: BLE001
                    sys.stderr.write(f"[warn] 召回失败：{exc!r}\n")
                    sys.stderr.flush()
            ball.set_monitoring(monitoring)
            last["monitoring"] = monitoring
            if risk != last["risk"]:
                ball.set_risk(risk)
                if risk == "high":
                    ball.trigger_alert(6.0)
                last["risk"] = risk
            if speak:
                # 手工播报：不看 message 有没有变，看到新序号就弹
                try:
                    if args.own_toast:
                        toast.show(str(speak)[:40], ball.center())
                    else:
                        ball.toast(str(speak)[:40])
                except Exception as exc:  # noqa: BLE001
                    sys.stderr.write(f"[warn] 播报失败：{exc!r}\n")
                    sys.stderr.flush()
            if message and (message, rx) != (last.get("message"), last.get("msg_rx")):
                # 13:36 起气泡用交付包自带的 ball.toast()：
                # 之前判它"不显示"，其实是被 WDA_EXCLUDEFROMCAPTURE 排除在截图外
                # （见提交 597f473 与文档 36 §7.3 第 4 条）。用 set_qa_capture(True)
                # 拿到"冻结背景 + 捕获可见"之后，这条路径在实拍里是正常的。
                # 自绘 OwnToast（DGBallToastX）留作兜底，默认不再走。
                try:
                    if args.own_toast:
                        toast.show(str(message)[:40], ball.center())
                    else:
                        ball.toast(str(message)[:40])
                except Exception as exc:  # noqa: BLE001
                    sys.stderr.write(f"[warn] 提示条失败：{exc!r}\n")
                    sys.stderr.flush()
                last["message"] = message
                last["msg_rx"] = rx
        # 状态改完强制重绘一帧：交付包的 worker 线程偶尔会停在旧帧上
        # （表现为"窗口还在、球不见了"），这里补一次同步重绘兜底。
        try:
            ball._refresh_bg(fast=False)
            ball._render()
        except Exception:
            pass

    _orig_ball_msg = ball.ball.on_message

    def _force_paint() -> None:
        """把球重新画一次。

        UpdateLayeredWindow 的窗口，ShowWindow/RedrawWindow 都不会让它重新出图 ——
        必须重新抓背景 + 重新渲染位图并推给窗口。球"窗口在、画面是空的"时，
        真正有效的只有这一条路。
        """
        b = ball_holder.get("ball")
        if b is None:
            return
        try:
            b._refresh_bg(fast=False)
        except Exception:
            pass
        try:
            b._render()
        except Exception:
            pass
        try:
            layered.user32.RedrawWindow(int(getattr(b.ball, "hwnd", 0)),
                                        None, None, 0x0001 | 0x0004 | 0x0100)
        except Exception:
            pass

    def _ball_msg(hwnd, msg, wp, lp):
        if msg == WM_APP_APPLY:
            try:
                _apply_pending()
            except Exception as exc:  # noqa: BLE001
                sys.stderr.write(f"[warn] 应用状态失败：{exc!r}\n")
                sys.stderr.flush()
            return 0
        if msg == WM_APP_REPAINT:
            try:
                _force_paint()
            except Exception as exc:  # noqa: BLE001
                sys.stderr.write(f"[warn] 重绘失败：{exc!r}\n")
                sys.stderr.flush()
            return 0
        if msg == WM_APP_REBUILD:
            try:
                _do_rebuild()
            except Exception as exc:  # noqa: BLE001
                sys.stderr.write(f"[warn] 改球径失败：{exc!r}\n")
                sys.stderr.flush()
            return 0
        return _orig_ball_msg(hwnd, msg, wp, lp) if _orig_ball_msg else None

    def _do_rebuild() -> None:
        """按设置页的 ball_scale 重建球（交付包没有 resize，只能销毁重来）。"""
        nonlocal ball, _orig_ball_msg, toast
        want = ui.get("want_scale")
        if not want:
            return
        target = max(0.4, min(2.0, float(want))) * layered.dpi_scale()
        if abs(target - ui.get("cur_scale", 0.0)) < 1e-6:
            return
        # 记"视觉中心"而不是左上角：球变大时从中心往外长，看着不跳。
        try:
            cx, cy = ball.center()
        except Exception:
            cx = cy = None
        if cx is None:
            pos = ui.get("pos") or load_pos()
        try:
            ball.destroy()
        except Exception as exc:  # noqa: BLE001
            sys.stderr.write(f"[warn] 销毁旧球：{exc!r}\n")
            sys.stderr.flush()
        ball = ball_ui.BallUI(target, on_action, initial_pos=load_pos(), on_pos_changed=save_pos)
        ball_holder["ball"] = ball
        _orig_ball_msg = ball.ball.on_message
        ball.ball.on_message = _ball_msg
        if allow_capture:
            for attr in ("ball", "shadow", "menu", "toast_win"):
                _set_capture_affinity(layered, getattr(ball, attr, None))
            if hasattr(ball, "set_qa_capture"):
                ball.set_qa_capture(True)
        if cx is not None:
            half = ball.win_size // 2
            ball.show(int(cx) - half, int(cy) - half)
        elif pos:
            ball.show(int(pos[0]), int(pos[1]))
        else:
            ball.show()
        ui["hidden"] = False
        ui["cur_scale"] = target
        try:
            toast = OwnToast(layered, glass, target)
        except Exception:
            pass
        try:
            ball.set_monitoring(bool(last.get("monitoring", True)))
            ball.set_risk(last.get("risk") or "low")
        except Exception:
            pass
        print(f"[ball] 球径已改为 {int(round(64 * target))}px")
        _force_paint()

        # 只补一次不够：紧跟 show() 抓背景会抓到还没画好的空屏。隔一段时间再补两次。
        def _late_paint() -> None:
            try:
                layered.user32.PostMessageW(
                    int(getattr(ball_holder.get("ball").ball, "hwnd", 0)), WM_APP_REPAINT, 0, 0)
            except Exception:
                pass

        threading.Timer(0.6, _late_paint).start()
        threading.Timer(1.8, _late_paint).start()

    ball.ball.on_message = _ball_msg

    # 设置页「保存」之后球要真的变。
    # 试过在进程内销毁重建 BallUI：窗口尺寸变了，但新窗口永远画不出东西
    # （UpdateLayeredWindow + set_qa_capture 的组合在重建路径上拿不到位图，
    # 补重绘、延迟重绘都救不回来）。所以改成"换球径 = 换个进程起球"：
    # 新进程从零建球，第一次绘制一定正常，位置也从 ball_pos.json 接着来。
    def _restart_with_scale(v: float) -> None:
        # 只比"设置值 vs 本进程启动时的 --scale"：相等就不动。
        # 之前用 BALL_RESTARTED 环境变量防套娃，那个标记会跟着新进程活下去，
        # 于是"改第一次生效，之后再改毫无反应"——这里不再用标记。
        if abs(float(v) - float(args.scale)) < 1e-6:
            return
        argv = [a for a in sys.argv[1:]]
        for i, a in enumerate(argv):
            if a == "--scale" and i + 1 < len(argv):
                argv[i + 1] = f"{float(v):.3f}"
                break
        else:
            argv += ["--scale", f"{float(v):.3f}"]
        env = dict(os.environ)
        env.pop("BALL_RESTARTED", None)
        cmd = [sys.executable, str(Path(__file__).resolve()), *argv]
        print(f"[ball] 球径改为 {float(v):.3f}，换进程重启：{' '.join(cmd)}", flush=True)
        try:
            subprocess.Popen(cmd, cwd=str(ROOT), env=env, close_fds=True,
                             creationflags=0x00000008)      # DETACHED_PROCESS
        except Exception as exc:  # noqa: BLE001
            print(f"[ball][warn] 重启失败：{exc!r}", flush=True)
            return
        app_state["running"] = False

    settings_poller = SettingsPoller(args.api, args.token, _restart_with_scale)
    settings_poller.start()

    def on_state(monitoring: bool, risk: str, message: str | None,
                 changed: bool, state: dict) -> None:
        # received_at 变新 = 后端收到了一条新事件（桌宠页的「召唤桌宠」就是发这个）。
        # 球被藏起来时，只要有事发生就自己回来，不用人记住去重启它。
        rx = (state or {}).get("received_at") or (state or {}).get("ts")
        summon = False
        if rx and rx != ui["last_rx"]:
            ui["last_rx"] = rx
            # 2026-12-11：用户点「隐藏悬浮球」之后 1 秒内被自动顶回来 —— 因为这里
            # 原本是「隐藏时只要有新事件就召回」，而桌宠有 10 秒心跳 + 每次状态变化
            # 都会推事件，等于藏不住。改成只有显式召唤才召回：桌宠页「召唤桌宠」按钮
            # 发的 event 带 act=summon（服务端把 body 原样存进 state）。
            st0 = state or {}
            seq = int(st0.get("summon_seq") or 0)
            if seq > int(ui.get("summon_seen") or 0):
                ui["summon_seen"] = seq
                summon = bool(ui["hidden"])
            elif str(st0.get("act") or "").strip().lower() == "summon":
                summon = bool(ui["hidden"])
        # 手工播报走单独的队列（state.speak / speak_seq）：普通事件消息会被
        # 桌宠心跳冲掉，按 message 变化去弹气泡，十次有九次弹不出来。
        speak = None
        try:
            seq = int((state or {}).get("speak_seq") or 0)
            sp = (state or {}).get("speak") or {}
            if seq > int(ui.get("speak_seen") or 0) and sp.get("text"):
                ui["speak_seen"] = seq
                speak = str(sp.get("text"))
        except Exception:  # noqa: BLE001
            speak = None
        with pending_lock:
            # 带上 rx：气泡去重按"事件"走，不按文本走。否则同一句话点第二次
            # 「让它播报一句」就哑了（12-11 现场：按钮点了没反应）。
            pending.append((monitoring, risk, message, summon, rx, speak))
        _auto_react(ball, state)
        try:
            layered.user32.PostMessageW(ball.ball.hwnd, WM_APP_APPLY, 0, 0)
        except Exception:
            pass

    poller = StatePoller(args.api, args.token, on_state)
    poller.start()

    def _heal(hwnd: int) -> None:
        if ui.get("hidden"):
            # 用户藏起来的球不救：救=重新显示，等于跟用户对着干
            return
        u = layered.user32
        u.ShowWindow(hwnd, 1)                                  # SW_SHOWNORMAL
        u.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0040)  # TOPMOST|NOSIZE|NOSIZE2
        # RedrawWindow 对 UpdateLayeredWindow 的窗口无效，真正让球出图的是 UI 线程里
        # 的"重新抓背景 + 重新渲染"，所以这里排队交回去，而不是原地刷。
        try:
            layered.user32.PostMessageW(int(hwnd), WM_APP_REPAINT, 0, 0)
        except Exception:
            pass

    def _rebuild_ball() -> None:
        # 没有待应用的球径时不要重建（重建出来的新球同样不会自动出图，等于白折腾）；
        # 这种情况只重绘。
        if not ui.get("want_scale"):
            try:
                layered.user32.PostMessageW(int(getattr(ball.ball, "hwnd", 0)), WM_APP_REPAINT, 0, 0)
            except Exception:
                pass
            return
        layered.user32.PostMessageW(ball.ball.hwnd, WM_APP_REBUILD, 0, 0)

    healer = BlankWatch(lambda: getattr(ball.ball, "hwnd", 0), _heal, _rebuild_ball,
                        is_hidden=lambda: bool(ui.get("hidden")))
    healer.start()

    print(f"[ball] 已启动：api={args.api}  ball_dir={ball_dir}")
    print("[ball] 右键球可隐藏；Ctrl+C 退出")
    try:
        layered.run_message_loop(lambda: app_state["running"])
    except KeyboardInterrupt:
        pass
    finally:
        poller.stop()
        settings_poller.stop()
        healer.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
