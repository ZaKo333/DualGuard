"""采集端的本地控制口（给网页用）。

为什么要这个：采集端（WGC 抓屏 + WASAPI 回环）必须跑成本机进程，网页没有这些权限；
但只要把"选窗口 / 开始 / 停止 / 状态"做成一个回环 HTTP 口，网页就能当采集端的遥控器，
整套产品只留一个交互窗口（Electron 壳）。

    python -m tools.capture_host --port 8770

接口（全部回环，不对外）：
    GET  /capture/windows       可抓窗口列表（腾讯会议优先）
    POST /capture/start         {"hwnd": 123456} 或 {"title": "腾讯会议"}
    POST /capture/stop
    GET  /capture/state         是否在采、采的谁、跑了多久
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE.parent                      # 程序
OUT = SRC / "out"
OUT.mkdir(exist_ok=True)

# list_windows() 要 `from tools.probe_windows import enum_windows`，
# 直接 `python tools\capture_host.py` 起时 sys.path[0] 是 tools\ 本身，import 会挂
# （表现为 /capture/windows 返回 500、页面下拉显示"没有可抓的窗口"）。
# 这里自己把 程序 塞进 sys.path，不依赖 launcher 传 PYTHONPATH。
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

# 桌面/任务栏/输入法这类窗口抓了没意义
SKIP_CLS = {"Progman", "WorkerW", "Shell_TrayWnd", "Windows.UI.Core.CoreWindow", "IME"}
MAX_WINDOWS = 40


def _log(msg: str) -> None:
    print(f"[capture-host] {msg}", flush=True)


# 播放器白名单：只认 ApplicationFrameHost 会把"照片""计算器"也当播放器
MEDIA_EXES = {
    "vlc.exe", "potplayermini64.exe", "potplayermini.exe",
    "mpc-hc64.exe", "mpc-be64.exe",
    "applicationframehost.exe", "microsoft.media.player.exe",
    "music.ui.exe", "video.ui.exe", "photos.exe",
}
MEDIA_MIN_AREA = 480 * 270     # 排掉小浮窗：播放器至少得有这么一块画面
# 光认出进程不够：ApplicationFrameHost 是通用 UWP 宿主，计算器/设置/照片都挂在它下面，
# 所以还要看标题有没有"媒体证据"（视频扩展名或播放器字样）。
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


def _is_meeting(title: str, exe: str) -> bool:
    t = (title or "").lower()
    e = (exe or "").lower()
    return ("腾讯会议" in t or "wemeet" in e or "tencent meeting" in t
            or "钉钉" in t or "zoom" in t)


def _kind(title: str, exe: str, width: int, height: int) -> str:
    """这一行是什么：meeting（会议）/ media（播放器）/ other。

    只回答"是什么"，不回答"拿它干什么"——下游怎么用是球和页面的事。
    1号 定的不变量：meeting 布尔恒等于 (kind == "meeting")，由下面 list_windows 保证。
    """
    if _is_meeting(title, exe):
        return "meeting"
    e = (exe or "").lower()
    if (e in MEDIA_EXES and (title or "").strip() and _looks_media(title)
            and int(width) * int(height) >= MEDIA_MIN_AREA):
        return "media"
    return "other"


_KIND_RANK = {"meeting": 0, "media": 1, "other": 2}


# 会议软件会挂一堆「看得见但没画面」的内部窗：腾讯会议的 XNNWndCls_ / Wemeet_Msg_Window、
# 1x1 的 GDI+ 崩溃处理器、242x36 的小浮条。它们会被 EnumWindows 认成 visible，
# 抢在真会议窗前面，WGC 一转 GraphicsCaptureItem 就抛
# `Failed to convert item to GraphicsCaptureItem`（12-11 现场踩到）。
JUNK_TITLE_PREFIX = ("xnnwndcls", "wemeet_msg_window", "default ime",
                     "msctfime", "gdi+ window")
# 显卡叠加层（NVIDIA/AMD/Xbox Game Bar）能被 EnumWindows 认成可见窗，但 WGC 一转
# GraphicsCaptureItem 就抛 `Failed to convert item`（12-12 第六轮现场踩到）；
# 自己家的壳/球也不能当采集源（会递归抓自己）。
JUNK_EXES = ("nvidia overlay.exe", "nvsphelper64.exe", "nvcontainer.exe",
             "gamebar.exe", "gamebarftserver.exe", "amdrsserv.exe")
JUNK_TITLE_SUBSTR = ("overlay", "nvidia geforce", "amd software")
SELF_TITLES = ("dualguard", "dgball", "dgballtoast")
MIN_ANY_AREA = 320 * 180       # 比这还小的基本是浮条/1x1 探针，采了也没画面


def _junk_title(title: str, exe: str = "") -> bool:
    t = (title or "").strip().lower()
    if not t:
        return True
    if t.startswith(JUNK_TITLE_PREFIX) or t.startswith(SELF_TITLES):
        return True
    if (exe or "").strip().lower() in JUNK_EXES:
        return True
    if any(s in t for s in JUNK_TITLE_SUBSTR):
        return True
    return len(t) == 36 and t.count("-") == 4      # GUID 命名的内部窗


def _kill_on_close_job(proc) -> "int | None":
    """把采集子进程放进「跟着宿主一起死」的 Job Object。

    三方测试 P1-3：硬杀 capture_host（崩溃 / 任务管理器结束进程）后，
    它起的 `python -m client.app` 会变成孤儿继续往服务端推流，会话里一直有新音频。
    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE 让宿主进程一没，句柄自动关闭，子进程被系统一起收掉。
    """
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class _Basic(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class _Io(ctypes.Structure):
            _fields_ = [("ReadOperationCount", ctypes.c_uint64),
                        ("WriteOperationCount", ctypes.c_uint64),
                        ("OtherOperationCount", ctypes.c_uint64),
                        ("ReadTransferCount", ctypes.c_uint64),
                        ("WriteTransferCount", ctypes.c_uint64),
                        ("OtherTransferCount", ctypes.c_uint64)]

        class _Ext(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", _Basic),
                        ("IoInfo", _Io),
                        ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t),
                        ("PeakJobMemoryUsed", ctypes.c_size_t)]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        job = k32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = _Ext()
        info.BasicLimitInformation.LimitFlags = 0x2000      # KILL_ON_JOB_CLOSE
        if not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
            k32.CloseHandle(job)
            return None
        if not k32.AssignProcessToJobObject(job, wintypes.HANDLE(int(proc._handle))):
            k32.CloseHandle(job)
            return None
        return job
    except Exception:            # 任务对象只是兜底，建不出来也要能正常采集
        return None


def _close_job(job) -> None:
    if not job:
        return
    try:
        import ctypes
        ctypes.windll.kernel32.CloseHandle(job)
    except Exception:            # noqa: BLE001
        pass


def _frames_of(st: dict) -> int:
    """从采集端日志尾里取最大「发帧 N」。"""
    best = 0
    for line in (st.get("log_tail") or []):
        m = re.search(r"发帧\s+(\d+)", line)
        if m:
            best = max(best, int(m.group(1)))
    return best


def _wgc_failed(st: dict) -> bool:
    txt = "\n".join(st.get("log_tail") or [])
    return ("GraphicsCaptureItem" in txt or "WGC 启动失败" in txt
            or "WGC 初始化失败" in txt)


def _wait_frames(seconds: float = 5.0) -> tuple:
    """等首帧。返回 (ok, state)。WGC 报错就立刻放弃，别干等到超时。"""
    t0 = time.time()
    while time.time() - t0 < seconds:
        st = CAP.state()
        if _frames_of(st) > 0:
            return True, st
        if _wgc_failed(st):
            return False, st
        time.sleep(0.4)
    st = CAP.state()
    return _frames_of(st) > 0, st


def list_windows() -> list[dict]:
    from tools.probe_windows import enum_windows

    wins = [w for w in enum_windows()
            if getattr(w, "cls", "") not in SKIP_CLS and (w.title or "").strip()
            and not _junk_title(w.title, w.exe)
            and int(w.width) * int(w.height) >= MIN_ANY_AREA]
    rows = [{"hwnd": int(w.hwnd), "title": (w.title or "")[:80], "exe": w.exe,
             "width": int(w.width), "height": int(w.height),
             "kind": _kind(w.title, w.exe, w.width, w.height)} for w in wins]
    for r in rows:
        r["meeting"] = (r["kind"] == "meeting")     # 不变量，别单独算一遍
    rows.sort(key=lambda r: -int(r["width"]) * int(r["height"]))
    rows.sort(key=lambda r: _KIND_RANK.get(str(r["kind"]), 9))
    return rows[:MAX_WINDOWS]


def _python() -> str:
    """用哪个解释器跑采集端。冻结成 exe 时 sys.executable 是这个 exe，得靠环境变量指回 python。"""
    env_py = os.environ.get("PY_SY") or os.environ.get("SHENYING_PY")
    if env_py and Path(env_py).exists():
        return env_py
    if getattr(sys, "frozen", False):
        cand = Path(os.environ.get("USERPROFILE", "")) / ".conda" / "envs" / "shenying" / "python.exe"
        if cand.exists():
            return str(cand)
    return sys.executable


class FrameTap(threading.Thread):
    """抓"被采集的那个窗口"的最新一帧，给网页里的实时画面用。

    为什么不用浏览器自己的 getDisplayMedia：Chromium 的窗口源走它那套 picker，
    实测对腾讯会议直接 NotReadableError（DirectComposition 窗口拿不到），只能退整屏。
    而采集端用的 windows_capture（WGC）抓同一个 hwnd 是正常的 —— 所以预览也走 WGC，
    顺便还能拿到"被抓的那块画面"，演示时和右侧判定对得上。
    """

    def __init__(self, hwnd: int, max_w: int = 960, fps: float = 4.0) -> None:
        super().__init__(daemon=True, name="frame-tap")
        self.hwnd = int(hwnd)
        self.max_w = int(max_w)
        self.min_interval = int(1000 / max(fps, 1.0))
        self.lock = threading.Lock()
        self._jpeg: bytes | None = None
        self.err = ""
        self.stop_flag = threading.Event()
        self.ctl = None

    # ------------------------------------------------------------------ 读
    def jpeg(self) -> bytes | None:
        with self.lock:
            return self._jpeg

    def stop(self) -> None:
        """只置位，不去碰 capture_control。

        实测：从 HTTP 请求线程调 ctl.stop() 会让整个进程静默退出
        （日志停在"采集已停"就没了）。WGC 的 control 只能在它自己的回调线程里停 ——
        on_frame_arrived 里已经加了"看到 stop_flag 就 stop"的分支。
        窗口静止时 WGC 本来就不产帧，回调不会再来，此时这个线程作为 daemon 一直挂着，
        进程退出时随之回收，不影响功能。
        """
        self.stop_flag.set()

    # ------------------------------------------------------------------ 跑
    def run(self) -> None:
        try:
            from windows_capture import WindowsCapture
        except Exception as e:                     # noqa: BLE001
            self.err = f"没有 windows_capture：{e}"
            return
        try:
            cap = WindowsCapture(
                window_hwnd=self.hwnd,
                cursor_capture=False,
                minimum_update_interval=self.min_interval,
            )
        except Exception as e:                     # noqa: BLE001
            self.err = f"WGC 初始化失败：{type(e).__name__}: {e}"
            return

        @cap.event
        def on_frame_arrived(frame, capture_control):   # noqa: ANN001, ARG001
            if self.stop_flag.is_set():
                try:
                    capture_control.stop()
                except Exception:
                    pass
                return
            try:
                import cv2
                import numpy as np

                buf = frame.frame_buffer
                if buf is None:
                    return
                arr = np.asarray(buf)
                if arr.ndim != 3:
                    return
                bgr = cv2.cvtColor(arr, cv2.COLOR_BGRA2BGR) if arr.shape[2] == 4 else arr
                h, w = bgr.shape[:2]
                if w > self.max_w:
                    s = self.max_w / float(w)
                    bgr = cv2.resize(bgr, (self.max_w, max(1, int(h * s))))
                ok, enc = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), 75])
                if ok:
                    with self.lock:
                        self._jpeg = enc.tobytes()
            except Exception:
                pass

        @cap.event
        def on_closed():                                # noqa: ANN202
            self.err = "窗口已关闭"
            self.stop_flag.set()

        try:
            self.ctl = cap.start_free_threaded()
            self.ctl.wait()
        except Exception as e:                     # noqa: BLE001
            self.err = f"WGC 运行失败：{type(e).__name__}: {e}"


class Capture:
    """只管一个子进程；同一时刻只允许一路采集。"""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.proc: subprocess.Popen | None = None
        self.job = None
        self.hwnd = 0
        self.title = ""
        self.started = 0.0
        self.log_path: Path | None = None
        # 页面里那块「实时画面」到底接上没有：由 capture-preview.js 回报
        self.preview: dict = {}
        self.roi_norm: tuple | None = None
        # WGC 预览（拿被采窗口本身，而不是浏览器那套屏幕捕获）
        self.tap: subprocess.Popen | None = None
        self.err = ""                 # 采集为什么停的（窗口关了 / 采集端崩了）
        self._watch_stop = False

    def set_preview(self, info: dict) -> None:
        with self.lock:
            self.preview = dict(info or {})

    def running(self) -> bool:
        with self.lock:
            return self.proc is not None and self.proc.poll() is None

    def state(self) -> dict:
        with self.lock:
            alive = self.proc is not None and self.proc.poll() is None
            d = {"running": alive, "hwnd": self.hwnd, "title": self.title,
                 "pid": (self.proc.pid if alive else 0),
                 "since_s": round(time.time() - self.started, 1) if alive else 0.0,
                 "returncode": (None if alive or self.proc is None else self.proc.returncode),
                 "error": self.err}
            d["roi_norm"] = list(self.roi_norm) if self.roi_norm else None
        tail = []
        if self.log_path and self.log_path.exists():
            try:
                tail = self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-8:]
            except OSError:
                tail = []
        d["log_tail"] = tail
        d["preview"] = dict(self.preview)
        return d

    def start_tap(self, hwnd: int) -> None:
        """预览抓帧单独起一个进程（tools/frame_tap.py）。

        不能在本进程里开 WGC：同一个 hwnd 开第二次会把整个进程带走（实测第二轮
        start 直接连接被 reset）。子进程用 taskkill /T /F 收，这条路验证过不会波及自己。
        """
        self.stop_tap()
        out = OUT / "tap.jpg"
        cmd = [_python(), "-u", "-m", "tools.frame_tap", "--hwnd", str(hwnd), "--out", str(out)]
        env = dict(os.environ)
        env["PYTHONPATH"] = str(SRC) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONNOUSERSITE"] = "1"          # 别让用户级 site-packages 顶掉随包的 cv2
        # 不加 -u / PYTHONUNBUFFERED 时 print 会攒着，启动首屏那两条最关键的日志要等 40 秒才落盘
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONUTF8"] = "1"
        env.pop("ELECTRON_RUN_AS_NODE", None)
        try:
            fh = open(OUT / "frame_tap.log", "w", encoding="utf-8")   # noqa: SIM115
            self.tap = subprocess.Popen(
                cmd, cwd=str(SRC), env=env, stdout=fh, stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            _log(f"预览抓帧已启动 pid={self.tap.pid} hwnd={hwnd} -> {out.name}")
        except Exception as e:                     # noqa: BLE001
            self.tap = None
            _log(f"预览抓帧启动失败：{e!r}")

    def stop_tap(self) -> None:
        p = self.tap
        self.tap = None
        if p is None or p.poll() is not None:
            return
        try:
            subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"],
                           capture_output=True, timeout=10,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.SubprocessError):
            p.terminate()

    def frame_jpeg(self) -> bytes | None:
        """读 tools/frame_tap.py 写出来的那张图；超过 3 秒没更新就当没有。"""
        p = OUT / "tap.jpg"
        try:
            if not p.exists() or time.time() - p.stat().st_mtime > 3.0:
                return None
            data = p.read_bytes()
            return data or None
        except OSError:
            return None

    @staticmethod
    def _hwnd_alive(hwnd: int) -> bool:
        try:
            import ctypes
            return bool(ctypes.windll.user32.IsWindow(int(hwnd)))
        except Exception:  # noqa: BLE001
            return True          # 查不了就当活着，宁可不停

    def _frames_in_log(self) -> int:
        """采集端日志里最后一条「发帧 N」的 N；没有就 0。"""
        if not self.log_path or not self.log_path.exists():
            return 0
        try:
            txt = self.log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return 0
        last = 0
        for line in txt.splitlines():
            i = line.find("发帧 ")
            if i >= 0:
                j = k = i + 3
                while k < len(line) and line[k].isdigit():
                    k += 1
                if k > j:
                    last = max(last, int(line[j:k]))
        return last

    def _watch_target(self, hwnd: int) -> None:
        """目标窗口被关掉后自动停采集。

        2026-12-11 第四轮 P2-3：关掉播放器后采集端仍 running、每 2 秒刷一条
        「窗口已关闭」，`/capture/frame.jpg` 404，用户不知道要重新选窗。
        """
        misses = 0
        # 第五轮 P1-5：WGC 每帧失败（The target source has been closed）时进程还 running、
        # 页面显示「采集中」，却一帧都出不去。同一个「发帧」数卡住 20 秒就收掉，
        # 让页面如实变成「没在采 + 原因」，用户知道要重新选窗。
        # 12-12 第五轮现场：腾讯会议的手机视频小窗只给得出 1 帧，之后 WGC 再也拿不到画，
        # 旧逻辑 20 秒后直接收摊 —— 用户看到的是「采集中却一直黑、然后莫名停了」。
        # 改成：卡住就先换下一个候选窗（最多 3 个），都不行才停，并把原因写清楚。
        last_frames = -1
        stall = 0
        tried = {int(hwnd)}
        while not self._watch_stop:
            time.sleep(2.0)
            if self._watch_stop:
                return
            p = self.proc
            if p is None or p.poll() is not None:
                return
            if self._hwnd_alive(hwnd):
                misses = 0
                cur = self._frames_in_log()
                if cur > last_frames:
                    last_frames, stall = cur, 0
                else:
                    stall += 2
                    if stall >= 20:
                        nxt = self._switch_candidate(tried)
                        if nxt:
                            hwnd = nxt
                            last_frames, stall = -1, 0
                            tried.add(int(hwnd))
                            continue
                        self.err = ("采集窗口连续 20 秒没有新画面（WGC 抓不到：窗口被关闭/最小化/"
                                    "独占全屏/放在别的虚拟桌面），换过候选也没成，已停止；请重新选窗口")
                        _log(f"[warn] {self.err}")
                        self.stop()
                        return
                continue
            misses += 1
            if misses < 3:          # 连查 3 次（约 6 秒）都不在才算真关了
                continue
            self.err = "目标窗口已关闭（或被系统回收），采集已自动停止；请重新选窗口再开始"
            _log(f"[watch] hwnd={hwnd} 已消失，自动停止采集")
            try:
                self.stop()
            except Exception as e:       # noqa: BLE001
                _log(f"[watch] 停止失败：{e!r}")
            return

    def _switch_candidate(self, tried: set) -> int:
        """当前窗卡住了：换一个没试过的候选窗重启采集，成功返回新 hwnd，否则 0。"""
        try:
            cands = [w for w in list_windows() if int(w["hwnd"]) not in tried][:3]
        except Exception as exc:            # noqa: BLE001
            _log(f"[auto] 枚举候选失败：{exc!r}")
            return 0
        for w in cands:
            self._stop_impl()
            r = self.start(int(w["hwnd"]), w["title"], None)
            if not r.get("ok"):
                continue
            ok, _st = _wait_frames(4.0)
            if ok:
                _log(f"[auto] 上一个窗口抓不到画面，自动改 {w['title']!r}（{w['kind']}）")
                return int(w["hwnd"])
        return 0

    def start(self, hwnd: int, title: str, roi_norm: tuple | None = None) -> dict:
        if self.running():
            # 换窗口不该逼用户先点「停止采集」：同一个窗再点就是幂等，换一个窗就直接切。
            # 12-12 现场：演示时想切到另一个窗，必须先停再起，中间那段空窗被记成"卡顿"。
            if hwnd and int(hwnd) != int(self.hwnd or 0):
                _log(f"换窗口：{self.hwnd} → {hwnd}，先停旧的再起")
                self._stop_impl()
                time.sleep(0.25)
            else:
                return {"ok": False, "error": "已经在采这个窗口了", **self.state()}
        if not hwnd:
            return {"ok": False, "error": "没给 hwnd"}
        if not (title or "").strip():
            # 页面只传 hwnd；标题留空会让状态栏显示成「采集中 · · 0.5s」
            for row in list_windows():
                if int(row.get("hwnd") or 0) == int(hwnd):
                    title = str(row.get("title") or "")
                    break
        ts = time.strftime("%H%M%S")
        self.log_path = OUT / f"capture_{ts}.log"
        # 换窗口就丢掉上一次的框：归一化坐标是"相对上一块画面"的，套到新窗口上
        # 会指着完全不相干的地方（今天实测：框还在、人没了，平台一路"补丁内检不到脸"）。
        if roi_norm and self.hwnd and int(hwnd) != int(self.hwnd):
            _log(f"换窗口 hwnd {self.hwnd}→{hwnd}，丢弃上一次的手动框选")
            roi_norm = None
        # 注意：--i-consent 是 ui.py 的参数，app.py（headless）不认；headless 没有界面也不需要弹窗
        cmd = [_python(), "-u", "-m", "client.app", "--headless", "--hwnd", str(hwnd)]
        if roi_norm:
            # 手动框选：归一化坐标（0~1）交给采集端，窗口缩放不会漂。
            cmd += ["--roi", ",".join(f"{float(v):.4f}" for v in roi_norm)]
        env = dict(os.environ)
        env["PYTHONPATH"] = str(SRC) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        # 采集端会往 stdout 打中文和符号；GBK 控制台编不出就抛 UnicodeEncodeError 整个进程退出
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        env.pop("ELECTRON_RUN_AS_NODE", None)
        fh = open(self.log_path, "w", encoding="utf-8")   # noqa: SIM115 - 交给子进程持有
        with self.lock:
            self.proc = subprocess.Popen(
                cmd, cwd=str(SRC), env=env, stdout=fh, stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            self.hwnd, self.title, self.started = hwnd, title, time.time()
            self.err = ""
            pid = self.proc.pid
            self.job = _kill_on_close_job(self.proc)
        picked = {"hwnd": int(hwnd), "title": title,
                  "kind": self._kind_of(hwnd) or "other"}
        _log(f"采集启动 pid={pid} hwnd={hwnd} {title!r} kind={picked['kind']} log={self.log_path.name}")
        # 预览单独开一路 WGC：拿的就是这个窗口，和采集端看到的是同一块画面
        self.start_tap(hwnd)
        self._watch_stop = False
        threading.Thread(target=self._watch_target, args=(int(hwnd),),
                         daemon=True, name="cap-watch").start()
        time.sleep(1.2)                      # 给它时间连上 WS，状态查询才有意义
        st = self.state()
        # 2号 16:45 坑 B：没带 hwnd 时到底挑了谁，页面上看不出来，排查多花半小时。
        # 把"这一路采的是谁"原样回给调用方（页面/球都拿得到），日志里也有一行 [picked]。
        st["picked"] = picked
        if not st["running"]:
            st["hint"] = f"启动后立刻退出了，看 {self.log_path}"
        return {"ok": st["running"], **st}

    @staticmethod
    def _kind_of(hwnd: int) -> str:
        """按 list_windows() 的行反查 kind（只用于回报，不参与任何判定）。"""
        try:
            for row in list_windows():
                if int(row.get("hwnd") or 0) == int(hwnd):
                    return str(row.get("kind") or "")
        except Exception:                     # 枚举失败不该把启动搞挂
            pass
        return ""

    def stop(self) -> dict:
        self._watch_stop = True
        return self._stop_impl()

    def _stop_impl(self) -> dict:
        """真正停子进程；**不动** _watch_stop，给看护线程换窗口时用。"""
        with self.lock:
            p = self.proc
        if p is None or p.poll() is not None:
            return {"ok": True, "note": "本来就没在采", **self.state()}
        try:
            subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"],
                           capture_output=True, timeout=10,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.SubprocessError):
            p.terminate()
        try:
            p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            p.kill()
        self.stop_tap()
        _close_job(self.job)
        self.job = None
        _log("采集已停")
        return {"ok": True, **self.state()}


CAP = Capture()


class Handler(BaseHTTPRequestHandler):
    server_version = "DualGuardCaptureHost/1.0"

    def log_message(self, fmt, *args):   # 别把每 0.7 秒一次的状态轮询刷进日志
        if "/capture/state" not in (args[0] if args else ""):
            _log(fmt % args)

    # ---------------------------------------------------------------- 工具
    def _cors(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")   # file:// 的 Origin 是 null
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Max-Age", "600")

    def _send(self, code: int, obj: dict) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self._cors()
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            return {}

    # ---------------------------------------------------------------- 路由
    def do_OPTIONS(self) -> None:                     # noqa: N802
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:                         # noqa: N802
        path = self.path.split("?")[0]
        if path in ("/capture/windows", "/capture/window_list"):
            try:
                wins = list_windows()
            except Exception as e:                    # noqa: BLE001
                self._send(500, {"ok": False, "error": f"枚举窗口失败：{e}"})
                return
            self._send(200, {"ok": True, "windows": wins, "count": len(wins)})
        elif path == "/capture/state":
            self._send(200, {"ok": True, **CAP.state()})
        elif path == "/capture/frame.jpg":
            # 网页里的「实时画面」直接 <img src="/capture/frame.jpg?ts=…"> 轮询这一路。
            # 走 WGC 抓被采窗口本身，不依赖 Chromium 的屏幕捕获。
            jpg = CAP.frame_jpeg()
            if not jpg:
                self._send(404, {"ok": False, "error": "还没有画面（采集没在跑，或窗口抓不到）"})
                return
            self._send_bytes(200, jpg, "image/jpeg")
        elif path in ("/", "/capture"):
            self._send(200, {"ok": True, "service": "capture-host",
                             "routes": ["/capture/windows", "/capture/start",
                                        "/capture/stop", "/capture/state"]})
        else:
            self._send(404, {"ok": False, "error": f"没有 {path}"})

    def do_POST(self) -> None:                        # noqa: N802
        path = self.path.split("?")[0]
        body = self._body()
        if path == "/capture/start":
            hwnd = int(body.get("hwnd") or 0)
            title = str(body.get("title") or "")
            rect = body.get("rect") or None
            roi_norm = None
            if isinstance(rect, (list, tuple)) and len(rect) == 4:
                try:
                    vals = tuple(float(v) for v in rect)
                    if all(0.0 <= v <= 1.0 for v in vals):
                        roi_norm = vals
                except (TypeError, ValueError):
                    roi_norm = None
            if not hwnd and title:
                hit = [w for w in list_windows() if title.lower() in w["title"].lower()]
                if not hit:
                    self._send(404, {"ok": False, "error": f"没有标题含「{title}」的窗口"})
                    return
                hwnd, title = hit[0]["hwnd"], hit[0]["title"]
            if not hwnd:
                # 2号 16:45 坑 B 的根：不带 hwnd 时"挑第一条"是调用方（页面/球）干的，
                # 桌面上有个腾讯会议窗口就会被优先选中 —— 采 30 秒一次首警都不出。
                # 这里不猜，直接把候选列回去，让调用方显式选。
                cands = [{"hwnd": w["hwnd"], "title": w["title"], "kind": w["kind"]}
                         for w in list_windows()[:5]]
                self._send(400, {"ok": False,
                                 "error": "没给 hwnd：请在 candidates 里显式选一个再开始",
                                 "hint": "meeting 是会议窗（会被优先排序），演示幕 4 要选 media",
                                 "candidates": cands})
                return
            CAP.roi_norm = roi_norm  # 重启后 state 里还看得见这次框的范围
            r = CAP.start(hwnd, title, roi_norm)
            ok = False
            st = r
            if r.get("ok"):
                ok, st = _wait_frames(5.0)
            if ok:
                self._send(200, {**r, "auto": False, "frames": _frames_of(st)})
                return
            # 12-12 第六轮：选中的窗抓不到画面（显卡叠加层 / 受保护 / 已关）时
            # 自动换下一个候选，而不是把「采集中但 0 帧」甩给用户。
            first = (st.get("log_tail") or [""])[-1]
            tried = [int(hwnd)]
            for w in list_windows():
                if int(w["hwnd"]) in tried or len(tried) >= 4:
                    continue
                tried.append(int(w["hwnd"]))
                CAP.stop()
                r2 = CAP.start(int(w["hwnd"]), w["title"], None)
                if not r2.get("ok"):
                    continue
                ok2, st2 = _wait_frames(4.0)
                if ok2:
                    _log(f"[auto] 候选 {title!r} 抓不到画面，自动改 {w['title']!r}"
                         f"（{w['kind']}）")
                    self._send(200, {**r2, "auto": True, "frames": _frames_of(st2),
                                     "first_error": first})
                    return
            CAP.stop()
            self._send(200, {**st, "ok": False,
                             "error": f"候选窗都抓不到画面（试了 {len(tried)} 个）",
                             "first_error": first})
        elif path == "/capture/stop":
            self._send(200, CAP.stop())
        elif path == "/capture/preview":
            # 页面里的「实时画面」接上流之后回报一次；没有它就只能靠肉眼判断
            CAP.set_preview(body if isinstance(body, dict) else {})
            self._send(200, {"ok": True})
        else:
            self._send(404, {"ok": False, "error": f"没有 {path}"})


def main() -> int:
    ap = argparse.ArgumentParser(description="采集端本地控制口（网页当遥控器用）")
    ap.add_argument("--port", type=int, default=int(os.environ.get("SHENYING_CAPTURE_PORT", "8770")))
    ap.add_argument("--host", default="127.0.0.1")
    args = ap.parse_args()

    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    srv.daemon_threads = True
    _log(f"监听 http://{args.host}:{args.port}   （Python {sys.version.split()[0]}）")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        _log("收到 Ctrl+C")
    finally:
        if CAP.running():
            CAP.stop()
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
