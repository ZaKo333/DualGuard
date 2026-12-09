"""DualGuard 双模鉴真 · 桌面版入口（WinForms + WebView2 原生窗口）。

与 app.py（浏览器版）的区别：
  · 不再打开浏览器，而是用 WinForms 窗口内嵌 WebView2；
  · 启动过程用自带的启动页显示进度（上游模型 20~40 秒）；
  · 同一进程托管两个网页：登录页 /index.html → 监控台 /monitor；
  · 关闭窗口即结束本次启动的上游模型与本地服务。

用法：
    DualGuard.exe                正常启动
    DualGuard.exe --dev          打开开发者工具（调试用）
    DualGuard.exe --skip-upstream   只起界面与本地服务（不加载模型）
"""

from __future__ import annotations

import argparse
import ctypes
import json
import logging
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

APP_NAME = "DualGuard 双模鉴真"
APP_VERSION = "1.0.0"
APP_ID = "DualGuard.Desktop.V3"
MUTEX_NAME = r"Local\DualGuard.Desktop.V3.Instance"

BACKEND_PORT = 8000
# 与 gui_backend.py 的 BUILD 保持一致：不一致就说明 8000 上是旧进程。
BACKEND_BUILD = "2026-12-04-v21"
# 2026-12-04 接入最新后端：上游档案只剩 v2.1 一套，端口固定 20091
# （configs/server.yaml 的 recheck.url / audio_recheck.url 必须是同一个数）。
UPSTREAM_PORT = 20091
# 活体核验：上游套件里的 h5-realhuman（Flask + waitress），默认 20090。
# 它和鉴伪模型是两个进程：挂了不影响主链路，只是活体不可用。
LIVENESS_PORT = 20090
TOKEN = "dev-token"
BASE_URL = f"http://127.0.0.1:{BACKEND_PORT}"
INDEX_URL = f"{BASE_URL}/index.html"
MONITOR_URL = f"{BASE_URL}/monitor"
UPSTREAM_BASE = f"http://127.0.0.1:{UPSTREAM_PORT}"
LIVENESS_BASE = f"http://127.0.0.1:{LIVENESS_PORT}"


def _is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def _app_dir() -> Path:
    if _is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


HERE = _app_dir()
RES_DIR = Path(getattr(sys, "_MEIPASS", HERE))
WEB_DIR = HERE / "web"
LOGS_DIR = HERE / "logs"
VENV_PY = HERE / ".venv" / "Scripts" / "python.exe"

# 最新后端（v2.1 判定层 + 证据轴）直接随前端落地在本目录的 backend\ 下，
# 不再依赖兄弟目录「前端网页101版本二」里的旧后端。
PROJECT = HERE / "backend"
SRC = PROJECT / "素材与源码"
# 上游套件仍是 2.4GB 权重，按仓库约定不复制，引用现成的 v2.1 套件。
SUITE_ROOT = Path(r"D:\项目\前端网页101版本二\DualGuard-main\鉴真模型2")
SUITE = SUITE_ROOT / "RealHuman-Detection-Suite-v2.1" / "RealHuman-Detection-Suite"
DETECTOR = SUITE / "rh-ai-detector"
# 上游用 OpenCV 读 ONNX，中文路径会静默失败；必须走 ASCII junction。
SHIM = SRC / "_windows_shim"
JUNCTION = Path(r"C:\rh-suite2")
# v2.1 套件不带 .venv，安装时从 v2.0 的同一套依赖复制过来（onnxruntime/numpy/opencv）。
UPSTREAM_PY = PROJECT / "rhai-venv" / "Scripts" / "python.exe"
SECRETS = PROJECT / "secrets.env"

APP_DATA = Path(os.environ.get("LOCALAPPDATA", os.environ.get("TEMP", "."))) / "DualGuard"
RUNTIME_DIR = APP_DATA / "runtime"
WEBVIEW_DATA = APP_DATA / "WebView2"
LOG_FILE = LOGS_DIR / "desktop.log"

log = logging.getLogger("dualguard")


def resource_path(name: str) -> Path:
    p = RES_DIR / name
    if p.exists():
        return p
    return HERE / name


def _truncate(path: Path, limit: int = 8 * 1024 * 1024) -> None:
    try:
        if path.is_file() and path.stat().st_size > limit:
            path.write_bytes(b"")
    except OSError:
        pass


def setup_logging() -> None:
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    _truncate(LOG_FILE)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S")
    handler = logging.FileHandler(LOG_FILE, encoding="utf-8")
    handler.setFormatter(fmt)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)
    if sys.stderr is not None:
        stream = logging.StreamHandler(sys.stderr)
        stream.setFormatter(fmt)
        root.addHandler(stream)


def msgbox(text: str, title: str = APP_NAME, flags: int = 0x10) -> None:
    try:
        ctypes.windll.user32.MessageBoxW(0, text, title, flags)
    except Exception:  # noqa: BLE001
        pass


def port_open(port: int, timeout: float = 0.35) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        return s.connect_ex(("127.0.0.1", port)) == 0


def http_json(url: str, headers: dict[str, str] | None = None, timeout: float = 2.0):
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except Exception:  # noqa: BLE001
        return None


def http_status(url: str, headers: dict[str, str] | None = None, timeout: float = 2.0) -> int:
    req = urllib.request.Request(url, headers=headers or {}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return int(r.status)
    except urllib.error.HTTPError as e:
        return int(e.code)
    except Exception:  # noqa: BLE001
        return 0


def tail(path: Path, lines: int = 14) -> str:
    try:
        data = path.read_text("utf-8", errors="replace").splitlines()
        return "\n".join(data[-lines:])
    except Exception:  # noqa: BLE001
        return ""


def pid_listening(port: int) -> int | None:
    """取监听某端口的 pid（netstat 解析，避免引入 psutil）。"""
    try:
        out = subprocess.run(["netstat", "-ano", "-p", "tcp"], capture_output=True,
                             text=True, timeout=6).stdout
    except Exception:  # noqa: BLE001
        return None
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[1].endswith(f":{port}") and parts[3].upper() == "LISTENING":
            try:
                return int(parts[4])
            except ValueError:
                continue
    return None


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class _BASIC_LIMITS(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class _EXTENDED_LIMITS(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BASIC_LIMITS),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class ProcessJob:
    """把子进程放进 Job Object：桌面程序异常退出时一并结束，避免模型进程残留。"""

    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
    JobObjectExtendedLimitInformation = 9
    PROCESS_SET_QUOTA = 0x0100
    PROCESS_TERMINATE = 0x0001

    def __init__(self) -> None:
        self.handle = None
        if os.name != "nt":
            return
        try:
            k32 = ctypes.windll.kernel32
            self.handle = k32.CreateJobObjectW(None, None)
            if not self.handle:
                return
            info = _EXTENDED_LIMITS()
            info.BasicLimitInformation.LimitFlags = self.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not k32.SetInformationJobObject(
                self.handle, self.JobObjectExtendedLimitInformation,
                ctypes.byref(info), ctypes.sizeof(info),
            ):
                k32.CloseHandle(self.handle)
                self.handle = None
        except Exception:  # noqa: BLE001
            self.handle = None

    def assign(self, pid: int) -> None:
        if not self.handle or os.name != "nt":
            return
        try:
            k32 = ctypes.windll.kernel32
            h = k32.OpenProcess(self.PROCESS_SET_QUOTA | self.PROCESS_TERMINATE, False, int(pid))
            if not h:
                return
            try:
                k32.AssignProcessToJobObject(self.handle, h)
            finally:
                k32.CloseHandle(h)
        except Exception:  # noqa: BLE001
            pass


class ServiceManager:
    """启动 / 复用 / 停止上游模型与本地 FastAPI 服务。"""

    def __init__(self, closing: threading.Event) -> None:
        self.closing = closing
        self.procs: list[subprocess.Popen] = []
        self.handles: list = []
        self.owned: dict[str, bool] = {"upstream": False, "backend": False}
        self.liveness_ready = False
        self.job = ProcessJob()

    # ---------- 基础 ----------
    def read_api_key(self) -> str:
        r"""上游密钥：优先 backend\secrets.env，其次套件自带 .env。

        v2.1 套件里没有 .env（仓库按设计不公开密钥），所以密钥统一由
        backend\secrets.env 提供，同一份值同时给上游 RHAI_API_KEY 和
        服务端 SHENYING_RECHECK_KEY / SHENYING_AUDIO_RECHECK_KEY。
        """
        import re

        if SECRETS.is_file():
            text = SECRETS.read_text("utf-8", errors="replace")
            m = re.search(r"^(?:UPSTREAM_API_KEY|SHENYING_RECHECK_KEY)\s*=\s*(\S+)", text, re.M)
            if m:
                return m.group(1).strip()
        env = DETECTOR / ".env"
        if env.is_file():
            m = re.search(r"^RHAI_API_KEY=(\S+)", env.read_text("utf-8", errors="replace"), re.M)
            if m:
                return m.group(1).strip()
        return os.environ.get("UPSTREAM_API_KEY", "").strip()

    def ensure_junction(self) -> tuple[bool, str]:
        if JUNCTION.exists():
            if (JUNCTION / "rh-ai-detector" / "app.py").is_file():
                return True, "已就绪"
            subprocess.run(["cmd", "/c", "rmdir", str(JUNCTION)], capture_output=True)
        if not (SUITE / "rh-ai-detector" / "app.py").is_file():
            return False, f"找不到上游套件：{SUITE}"
        subprocess.run(["cmd", "/c", "mklink", "/J", str(JUNCTION), str(SUITE)],
                       capture_output=True, text=True)
        if (JUNCTION / "rh-ai-detector" / "app.py").is_file():
            return True, f"{JUNCTION} -> {SUITE}"
        return False, f"无法创建 ASCII junction（{JUNCTION}）"

    def _spawn(self, name: str, argv: list[str], cwd: Path, env: dict, log_path: Path) -> subprocess.Popen:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        _truncate(log_path)
        fh = open(log_path, "ab", buffering=0)
        fh.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} start {name} =====\n".encode("utf-8"))
        flags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
        p = subprocess.Popen(argv, cwd=str(cwd), env=env, stdout=fh,
                             stderr=subprocess.STDOUT, creationflags=flags)
        self.handles.append(fh)
        self.procs.append(p)
        self.job.assign(p.pid)
        log.info("启动 %s pid=%s 日志=%s", name, p.pid, log_path)
        return p

    def stop_all(self) -> None:
        for p in reversed(self.procs):
            if p.poll() is None:
                try:
                    p.terminate()
                except Exception:  # noqa: BLE001
                    pass
        deadline = time.time() + 4.0
        for p in self.procs:
            while p.poll() is None and time.time() < deadline:
                time.sleep(0.1)
        for p in self.procs:
            if p.poll() is None:
                try:
                    p.kill()
                except Exception:  # noqa: BLE001
                    pass
        for fh in self.handles:
            try:
                fh.close()
            except Exception:  # noqa: BLE001
                pass
        self.procs.clear()
        self.handles.clear()

    def stop_stale_backend(self) -> tuple[bool, str]:
        """收掉占用 8000 的旧后端（上一次启动遗留的 gui_backend 进程）。

        为什么需要：旧进程的 /healthz 是好的、/index.html 也可能在，盲目复用会
        让新前端连到旧后端——分数、字段、端口全是上一版。这里按 pid 停掉再自己起。
        """
        pid = pid_listening(BACKEND_PORT)
        if pid is None:
            return (not port_open(BACKEND_PORT)), "端口未被监听"
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, timeout=6)
        except Exception as exc:  # noqa: BLE001
            return False, f"taskkill pid={pid} 失败：{exc}"
        deadline = time.time() + 6
        while time.time() < deadline:
            if not port_open(BACKEND_PORT):
                return True, f"已停止旧后端 pid={pid}"
            time.sleep(0.2)
        return False, f"旧后端 pid={pid} 仍占用 {BACKEND_PORT}"

    # ---------- 上游模型 ----------
    def start_upstream(self, progress) -> tuple[bool, str]:
        key = self.read_api_key()
        if not key:
            return False, "上游 .env 里没有 RHAI_API_KEY"
        if port_open(UPSTREAM_PORT):
            data = http_json(f"{UPSTREAM_BASE}/api/health", {"X-API-Key": key}, 2.0)
            if data and data.get("code") == 0:
                return True, f"{UPSTREAM_PORT} 已在运行，直接复用"
            return False, f"{UPSTREAM_PORT} 端口被其它程序占用"
        if not UPSTREAM_PY.is_file():
            return False, f"上游虚拟环境不存在：{UPSTREAM_PY}"
        ok, msg = self.ensure_junction()
        if not ok:
            return False, msg

        env = os.environ.copy()
        env.update({
            "RHAI_HOST": "127.0.0.1",
            "RHAI_PORT": str(UPSTREAM_PORT),
            "RHAI_API_KEY": key,
            # 24 核机器上默认按逻辑核开并行区会把整机顶满；新后端的 start_all.bat
            # 同样固定 6 线程（上游一轮 1.9s、CPU 约一半）。
            "RHAI_INTRA_THREADS": "6",
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
            "PYTHONPATH": str(SHIM),
        })
        self._spawn(f"上游模型 {UPSTREAM_PORT}", [str(UPSTREAM_PY), "app.py"],
                    JUNCTION / "rh-ai-detector", env, LOGS_DIR / "upstream.log")
        self.owned["upstream"] = True

        started = time.time()
        deadline = started + 240
        last = 0.0
        while time.time() < deadline:
            if self.closing.is_set():
                return False, "已取消"
            p = self.procs[-1] if self.procs else None
            if p is not None and p.poll() is not None:
                return False, f"上游进程已退出（代码 {p.returncode}）\n{tail(LOGS_DIR / 'upstream.log')}"
            data = http_json(f"{UPSTREAM_BASE}/api/health", {"X-API-Key": key}, 2.0)
            if data and data.get("code") == 0:
                status = (data.get("data") or {}).get("status", "ok")
                return True, f"模型就绪（{status}）"
            now = time.time()
            if now - last > 1.0:
                last = now
                frac = min(0.98, (now - started) / 55.0)
                progress(frac, "正在加载 2.4GB 模型权重…")
            time.sleep(1.0)
        return False, f"上游 240 秒内没有就绪\n{tail(LOGS_DIR / 'upstream.log')}"

    # ---------- 活体核验服务 ----------
    def start_liveness(self) -> tuple[bool, str]:
        """启动 h5-realhuman（20090）。它挂了只影响活体，不影响鉴伪主链路。"""
        key = self.read_api_key()
        if not key:
            return False, "缺少上游密钥"
        if port_open(LIVENESS_PORT):
            data = http_json(f"{LIVENESS_BASE}/api/health", {"X-API-Key": key}, 2.0)
            if data and data.get("code") == 0:
                self.liveness_ready = True
                return True, f"{LIVENESS_PORT} 已在运行，直接复用"
            return False, f"{LIVENESS_PORT} 端口被其它程序占用"
        if not (JUNCTION / "h5-realhuman" / "app.py").is_file():
            return False, f"找不到活体服务：{JUNCTION / 'h5-realhuman'}"
        ok, msg = self.ensure_junction()
        if not ok:
            return False, msg

        env = os.environ.copy()
        env.update({
            "RH_HOST": "127.0.0.1",
            "RH_PORT": str(LIVENESS_PORT),
            "RH_API_KEY": key,
            # 转头判定阈值：上游默认 0.10（"明显转头"），真机上用户按提示转 1.5 秒
            # 常常只有 0.08~0.12；降到 0.08 提高召回，3 帧连续 + SfM + 炫瞳兜住误判。
            "RH_NOSE_OFF_TURN": "0.08",
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
            "PYTHONPATH": str(SHIM),
        })
        self._spawn(f"活体核验 {LIVENESS_PORT}", [str(UPSTREAM_PY), "app.py"],
                    JUNCTION / "h5-realhuman", env, LOGS_DIR / "liveness.log")

        deadline = time.time() + 60
        while time.time() < deadline:
            p = self.procs[-1] if self.procs else None
            if p is not None and p.poll() is not None:
                return False, f"活体服务已退出（代码 {p.returncode}）\n{tail(LOGS_DIR / 'liveness.log')}"
            data = http_json(f"{LIVENESS_BASE}/api/health", {"X-API-Key": key}, 2.0)
            if data and data.get("code") == 0:
                self.liveness_ready = True
                return True, "活体服务就绪"
            time.sleep(0.8)
        return False, f"活体服务 60 秒内没有就绪\n{tail(LOGS_DIR / 'liveness.log')}"

    # ---------- 本地服务 ----------
    def start_backend(self, runtime_dir: Path, progress) -> tuple[bool, str]:
        if port_open(BACKEND_PORT):
            data = http_json(f"{BASE_URL}/healthz", None, 2.0)
            if not (data and data.get("ok")):
                return False, f"{BACKEND_PORT} 端口被其它程序占用"
            info = http_json(f"{BASE_URL}/api/frontend-info",
                             {"Authorization": f"Bearer {TOKEN}"}, 2.0)
            same = bool(info) and info.get("build") == BACKEND_BUILD \
                and info.get("backend_src") == str(SRC)
            if same and http_status(f"{BASE_URL}/index.html", None, 3.0) == 200:
                return True, "8000 已在运行（同一版后端），直接复用"
            ok, why = self.stop_stale_backend()
            if not ok:
                return False, ("8000 端口被旧版服务占用，自动停止失败。\n"
                               f"{why}\n请先双击「停止网页版.bat」，再重新启动。")
            log.info("已停止旧后端：%s", why)
        if not VENV_PY.is_file():
            return False, f"后端虚拟环境不存在：{VENV_PY}"
        if not (SRC / "server" / "api" / "main.py").is_file():
            return False, f"找不到后端源码：{SRC}"

        env = os.environ.copy()
        env.update({
            "DUALGUARD_WEB_DIR": str(WEB_DIR),
            "DUALGUARD_BACKEND_SRC": str(SRC),
            "SHENYING_TOKEN": TOKEN,
            # 最新后端的复核器/音频复核器端口只有一处定义：默认 20091（v2.1 档案）。
            # 这里显式注入，避免 configs/server.yaml 被换回旧端口时静默超时。
            "SHENYING_FACE_BACKEND": "recheck",
            "SHENYING_RECHECK_URL": UPSTREAM_BASE,
            "SHENYING_RECHECK_KEY": self.read_api_key(),
            "SHENYING_AUDIO_RECHECK_URL": UPSTREAM_BASE,
            "SHENYING_AUDIO_RECHECK_KEY": self.read_api_key(),
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
        })
        if self.liveness_ready:
            # 活体服务确实起来了才启用；没起来就保持后端默认 false（前端会显示未接入）
            env.update({
                "SHENYING_LIVENESS": "1",
                "SHENYING_LIVENESS_URL": LIVENESS_BASE,
                "SHENYING_LIVENESS_KEY": self.read_api_key(),
            })
        self._spawn(
            "本地服务 8000",
            [str(VENV_PY), "-m", "uvicorn", "gui_backend:app",
             "--host", "127.0.0.1", "--port", str(BACKEND_PORT),
             "--app-dir", str(runtime_dir)],
            SRC, env, LOGS_DIR / "backend_gui.log",
        )
        self.owned["backend"] = True

        started = time.time()
        deadline = started + 120
        last = 0.0
        while time.time() < deadline:
            if self.closing.is_set():
                return False, "已取消"
            p = self.procs[-1] if self.procs else None
            if p is not None and p.poll() is not None:
                return False, f"本地服务已退出（代码 {p.returncode}）\n{tail(LOGS_DIR / 'backend_gui.log')}"
            data = http_json(f"{BASE_URL}/healthz", None, 1.5)
            if data and data.get("ok"):
                if http_status(f"{BASE_URL}/index.html", None, 2.0) == 200:
                    return True, "服务就绪"
            now = time.time()
            if now - last > 1.0:
                last = now
                frac = min(0.95, (now - started) / 18.0)
                progress(frac, "正在加载检测模块…")
            time.sleep(0.8)
        return False, f"本地服务 120 秒内没有就绪\n{tail(LOGS_DIR / 'backend_gui.log')}"


class DesktopApp:
    def __init__(self, dev: bool = False, skip_upstream: bool = False,
                 start_url: str = INDEX_URL) -> None:
        self.dev = dev
        self.force_skip_upstream = skip_upstream
        self.start_url = start_url
        self.lock = threading.RLock()
        self.closing = threading.Event()
        self.boot_thread: threading.Thread | None = None
        self.services = ServiceManager(self.closing)
        self.t0 = time.time()
        self.ui = None
        self._logs: list[str] = []
        self.state: dict = {
            "rev": 0,
            "phase": "checking",
            "percent": 0,
            "detail": "准备启动…",
            "steps": [
                {"label": "检查运行环境", "state": "wait", "hint": ""},
                {"label": f"上游模型 · {UPSTREAM_PORT}", "state": "wait", "hint": ""},
                {"label": f"本地服务 · {BACKEND_PORT}", "state": "wait", "hint": ""},
                {"label": "打开界面", "state": "wait", "hint": ""},
            ],
            "logs": [],
            "error": None,
            "version": APP_VERSION,
        }

    # ---------- 状态 ----------
    def _bump(self) -> None:
        self.state["rev"] += 1

    def set_state(self, **kw) -> None:
        with self.lock:
            self.state.update(kw)
            self._bump()

    def step(self, index: int, status: str, hint: str = "") -> None:
        with self.lock:
            steps = self.state["steps"]
            if 0 <= index < len(steps):
                steps[index]["state"] = status
                if hint:
                    steps[index]["hint"] = hint
            self._bump()

    def log_line(self, message: str) -> None:
        line = f"{time.strftime('%H:%M:%S')} {message}"
        log.info(message)
        with self.lock:
            self._logs.append(line)
            del self._logs[:-40]
            self.state["logs"] = list(self._logs)
            self._bump()

    def snapshot(self) -> dict:
        with self.lock:
            st = json.loads(json.dumps(self.state, ensure_ascii=False))
        st["elapsed"] = round(time.time() - self.t0, 1)
        return st

    def fail(self, title: str, message: str, detail: str = "", can_skip: bool = False) -> None:
        with self.lock:
            steps = self.state["steps"]
            for s in steps:
                if s["state"] == "run":
                    s["state"] = "fail"
                    s["hint"] = "失败"
            self.state.update({
                "phase": "error",
                "detail": message,
                "error": {"title": title, "message": message, "detail": detail, "canSkip": can_skip},
            })
            self._bump()
        log.error("%s: %s", title, message.replace("\n", " "))

    # ---------- 启动流程 ----------
    def check_environment(self, need_upstream: bool) -> str:
        for name in ("index.html", "monitor.html"):
            if not (WEB_DIR / name).is_file():
                return f"缺少前端页面：{WEB_DIR / name}"
        if not VENV_PY.is_file():
            return f"缺少后端运行环境：{VENV_PY}"
        if not (SRC / "server" / "api" / "main.py").is_file():
            return f"缺少后端源码：{SRC}"
        if need_upstream:
            if not (DETECTOR / "app.py").is_file():
                return f"缺少上游模型套件：{DETECTOR}"
            if not UPSTREAM_PY.is_file():
                return f"缺少上游运行环境：{UPSTREAM_PY}"
            if not self.services.read_api_key():
                return f"缺少上游密钥：{SECRETS}（UPSTREAM_API_KEY=…）"
        return ""

    def materialize_backend(self) -> Path:
        src = resource_path("gui_backend.py")
        if not src.is_file():
            raise FileNotFoundError("找不到 gui_backend.py")
        RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
        target = RUNTIME_DIR / "gui_backend.py"
        text = src.read_text("utf-8")
        if not target.is_file() or target.read_text("utf-8") != text:
            target.write_text(text, "utf-8")
        return RUNTIME_DIR

    def start_bootstrap(self, skip_upstream: bool = False) -> None:
        if self.boot_thread and self.boot_thread.is_alive():
            return
        self.boot_thread = threading.Thread(
            target=self._bootstrap, args=(skip_upstream,), daemon=True, name="bootstrap"
        )
        self.boot_thread.start()

    def _reset(self) -> None:
        with self.lock:
            self.t0 = time.time()
            self._logs = []
            self.state.update({
                "phase": "checking", "percent": 0, "detail": "检查运行环境…",
                "logs": [], "error": None,
                "steps": [
                    {"label": "检查运行环境", "state": "wait", "hint": ""},
                    {"label": f"上游模型 · {UPSTREAM_PORT}", "state": "wait", "hint": ""},
                    {"label": f"本地服务 · {BACKEND_PORT}", "state": "wait", "hint": ""},
                    {"label": "打开界面", "state": "wait", "hint": ""},
                ],
            })
            self._bump()

    def _progress_upstream(self, frac: float, text: str):
        self.set_state(phase="upstream",
                       percent=round(10 + max(0.0, min(1.0, frac)) * 48, 1),
                       detail=text)

    def _progress_backend(self, frac: float, text: str):
        self.set_state(phase="backend",
                       percent=round(62 + max(0.0, min(1.0, frac)) * 26, 1),
                       detail=text)

    def _bootstrap(self, skip_upstream: bool) -> None:
        try:
            self._reset()
            skip_upstream = skip_upstream or self.force_skip_upstream
            self.step(0, "run")
            self.log_line("检查运行环境…")
            problem = self.check_environment(need_upstream=not skip_upstream)
            if problem:
                self.fail("运行环境不完整", problem,
                          "请确认程序位于「前端整合V3」目录内，且完整保留 .venv、web 与上级模型目录。",
                          can_skip=False)
                return
            runtime_dir = self.materialize_backend()
            self.step(0, "ok", "已就绪")
            self.set_state(percent=8, detail="运行环境正常")

            # ---- 上游模型 ----
            self.step(1, "run")
            if skip_upstream:
                self.step(1, "ok", "已跳过")
                self.log_line("按设置跳过上游模型（仅界面模式）")
                self.set_state(percent=60, detail="已跳过上游模型")
            else:
                self.set_state(phase="upstream", percent=10, detail="正在启动上游模型…")
                self.log_line(f"启动上游模型（{UPSTREAM_PORT}）…")
                ok, msg = self.services.start_upstream(self._progress_upstream)
                if not ok:
                    self.step(1, "fail", "失败")
                    self.fail("上游模型启动失败", msg, tail(LOGS_DIR / "upstream.log"), can_skip=True)
                    return
                self.step(1, "ok", "就绪")
                self.log_line(f"上游模型：{msg}")
                self.set_state(percent=60, detail=msg)

            # ---- 活体核验服务（可选；失败只降级，不阻断启动） ----
            if not self.closing.is_set():
                self.set_state(phase="upstream", percent=60, detail="正在启动活体核验服务…")
                self.log_line(f"启动活体核验服务（{LIVENESS_PORT}）…")
                ok_lv, msg_lv = self.services.start_liveness()
                if ok_lv:
                    self.log_line(f"活体服务：{msg_lv}")
                else:
                    self.log_line(f"活体服务未启动（活体核验将显示未接入）：{msg_lv}")

            if self.closing.is_set():
                return

            # ---- 本地服务 ----
            self.step(2, "run")
            self.set_state(phase="backend", percent=62, detail="正在启动本地服务…")
            self.log_line(f"启动本地服务（{BACKEND_PORT}）…")
            ok, msg = self.services.start_backend(runtime_dir, self._progress_backend)
            if not ok:
                self.step(2, "fail", "失败")
                self.fail("本地服务启动失败", msg, tail(LOGS_DIR / "backend_gui.log"), can_skip=False)
                return
            self.step(2, "ok", "就绪")
            self.log_line(f"本地服务：{msg}")

            if self.closing.is_set():
                return

            # ---- 界面 ----
            self.step(3, "ok", "打开中")
            self.log_line("界面已就绪，正在打开界面…")
            self.set_state(phase="ready", percent=100, detail="界面已就绪",
                           url=self.start_url, error=None)
        except Exception as e:  # noqa: BLE001
            log.exception("启动流程异常")
            self.fail("启动过程出现异常", f"{type(e).__name__}: {e}", "", can_skip=False)

    def retry(self) -> None:
        if self.boot_thread and self.boot_thread.is_alive():
            return
        self.set_state(error=None)
        self.start_bootstrap(skip_upstream=self.force_skip_upstream)

    def skip(self) -> None:
        if self.boot_thread and self.boot_thread.is_alive():
            return
        self.set_state(error=None)
        self.start_bootstrap(skip_upstream=True)

    # ---------- 其他动作 ----------
    def open_logs(self) -> None:
        try:
            LOGS_DIR.mkdir(parents=True, exist_ok=True)
            os.startfile(str(LOGS_DIR))  # noqa: S606
        except Exception:  # noqa: BLE001
            msgbox(f"日志目录：{LOGS_DIR}", APP_NAME, 0x40)

    def open_browser(self) -> None:
        try:
            webbrowser.open(INDEX_URL)
        except Exception:  # noqa: BLE001
            pass

    def shutdown(self) -> None:
        if self.closing.is_set():
            return
        self.closing.set()
        log.info("正在停止本地服务…")
        self.services.stop_all()

    # ---------- 窗口记忆 ----------
    def geometry_file(self) -> Path:
        return APP_DATA / "window.json"

    def load_geometry(self) -> dict | None:
        try:
            data = json.loads(self.geometry_file().read_text("utf-8"))
            return data if isinstance(data, dict) else None
        except Exception:  # noqa: BLE001
            return None

    def save_geometry(self, rect: dict, maximized: bool) -> None:
        try:
            APP_DATA.mkdir(parents=True, exist_ok=True)
            self.geometry_file().write_text(
                json.dumps({"rect": rect, "maximized": maximized}, ensure_ascii=False), "utf-8"
            )
        except Exception:  # noqa: BLE001
            pass

    def ball_file(self) -> Path:
        return APP_DATA / "ball_pos.json"

    def load_ball_pos(self):
        try:
            data = json.loads(self.ball_file().read_text("utf-8"))
            return (int(data["x"]), int(data["y"]))
        except Exception:  # noqa: BLE001
            return None

    def save_ball_pos(self, x: int, y: int) -> None:
        try:
            APP_DATA.mkdir(parents=True, exist_ok=True)
            self.ball_file().write_text(
                json.dumps({"x": int(x), "y": int(y)}, ensure_ascii=False), "utf-8"
            )
        except Exception:  # noqa: BLE001
            pass

    def ball_source_file(self) -> Path:
        return APP_DATA / "ball_source.json"

    def load_ball_source(self) -> str:
        try:
            data = json.loads(self.ball_source_file().read_text("utf-8"))
            return "camera" if data.get("source") == "camera" else "screen"
        except Exception:  # noqa: BLE001
            return "screen"

    def save_ball_source(self, source: str) -> None:
        try:
            APP_DATA.mkdir(parents=True, exist_ok=True)
            self.ball_source_file().write_text(
                json.dumps({"source": "camera" if source == "camera" else "screen"}), "utf-8"
            )
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------- .NET 加载

CLR_READY = False
WinForms = None
Application = None
Color = None
Size = None
Rectangle = None
Point = None
Font = None
FormBorderStyleNone = None
FormBorderStyleSizable = None
Icon = None
WebView2 = None
CoreWebView2CreationProperties = None
CoreWebView2PermissionKind = None
CoreWebView2PermissionState = None
CoreWebView2PreferredColorScheme = None
CoreWebView2Environment = None
Thread = None
ThreadStart = None
ApartmentState = None


def load_dotnet() -> str:
    """加载 WinForms + WebView2 托管程序集，返回错误信息（空串表示成功）。"""
    global CLR_READY, WinForms, Application, Color, Size, Rectangle, Point, Font, Icon, WebView2
    global FormBorderStyleNone, FormBorderStyleSizable
    global CoreWebView2CreationProperties, CoreWebView2PermissionKind
    global CoreWebView2PermissionState, CoreWebView2PreferredColorScheme
    global CoreWebView2Environment, Thread, ThreadStart, ApartmentState

    if CLR_READY:
        return ""

    lib = resource_path("webview2")
    if not (lib / "Microsoft.Web.WebView2.WinForms.dll").is_file():
        lib = HERE / "build_tools" / "webview2"
    if not (lib / "Microsoft.Web.WebView2.WinForms.dll").is_file():
        return "缺少 WebView2 运行库文件（webview2 目录）。"

    native = lib / "runtimes" / "win-x64" / "native"
    for p in (str(lib), str(native)):
        os.environ["PATH"] = p + os.pathsep + os.environ.get("PATH", "")

    try:
        import clr  # type: ignore

        clr.AddReference("System.Windows.Forms")
        clr.AddReference("System.Drawing")
        clr.AddReference("System.Threading")
        clr.AddReference(str(lib / "Microsoft.Web.WebView2.Core.dll"))
        clr.AddReference(str(lib / "Microsoft.Web.WebView2.WinForms.dll"))

        import System.Drawing as Drawing
        import System.Windows.Forms as Forms
        from System.Threading import ApartmentState as AptState, Thread as DotNetThread, ThreadStart as TS
        from Microsoft.Web.WebView2.Core import (
            CoreWebView2Environment as Env,
            CoreWebView2PermissionKind as PermKind,
            CoreWebView2PermissionState as PermState,
            CoreWebView2PreferredColorScheme as Scheme,
        )
        from Microsoft.Web.WebView2.WinForms import (
            CoreWebView2CreationProperties as CreationProps,
            WebView2 as WebView2Control,
        )

        WinForms = Forms
        Application = Forms.Application
        Color = Drawing.Color
        Size = Drawing.Size
        Rectangle = Drawing.Rectangle
        Point = Drawing.Point
        Font = Drawing.Font
        FormBorderStyleNone = getattr(Forms.FormBorderStyle, "None")
        FormBorderStyleSizable = Forms.FormBorderStyle.Sizable
        Icon = Drawing.Icon
        WebView2 = WebView2Control
        CoreWebView2CreationProperties = CreationProps
        CoreWebView2PermissionKind = PermKind
        CoreWebView2PermissionState = PermState
        CoreWebView2PreferredColorScheme = Scheme
        CoreWebView2Environment = Env
        Thread = DotNetThread
        ThreadStart = TS
        ApartmentState = AptState
    except Exception as e:  # noqa: BLE001
        log.exception("加载 .NET / WebView2 失败")
        return f"加载 WebView2 组件失败：{type(e).__name__}: {e}"

    CLR_READY = True
    return ""


def webview2_version() -> str:
    try:
        return CoreWebView2Environment.GetAvailableBrowserVersionString() or ""
    except Exception:  # noqa: BLE001
        return ""


# ---------------------------------------------------------------- UI

class UiHost:
    def __init__(self, app: DesktopApp) -> None:
        self.app = app
        self.form = None
        self.core = None
        self.web = None
        self.menu = None
        self.status = None
        self.labels = {}
        self.timer = None
        self.navigated = False
        self.last_rev = -1
        self.fullscreen = False
        self.closing_done = False
        self.splash = ""
        self.webview_ready = False
        self.ball = None
        self.ball_state = {"stream": False, "detecting": False, "level": "low"}
        self._ball_armed = False
        self._ball_err_shown = False
        self.ball_source = self.app.load_ball_source()
        self._pending_screen = False
        self._auto_minimize = False
        self._screen_timer = None

    # ---------- 资源 ----------
    def _icon(self):
        try:
            p = resource_path("app.ico")
            if p.is_file():
                return Icon(str(p))
        except Exception:  # noqa: BLE001
            pass
        return None

    def _menu_item(self, parent, text, handler, display: str = ""):
        item = WinForms.ToolStripMenuItem(text)
        if display:
            item.ShortcutKeyDisplayString = display
        if handler is not None:
            item.Click += lambda s, e: handler()
        parent.DropDownItems.Add(item)
        return item

    def _build_menu(self):
        menu = WinForms.MenuStrip()
        menu.Font = Font("Microsoft YaHei UI", 9.0)
        menu.Padding = WinForms.Padding(6, 2, 0, 2)
        menu.BackColor = Color.FromArgb(253, 253, 253)

        app_menu = WinForms.ToolStripMenuItem("应用(&A)")
        self._menu_item(app_menu, "重新加载界面", self.reload, "F5")
        self._menu_item(app_menu, "回到登录页", self.go_index, "Ctrl+H")
        self._menu_item(app_menu, "直接进入监控台", self.go_monitor)
        app_menu.DropDownItems.Add(WinForms.ToolStripSeparator())
        self._menu_item(app_menu, "在浏览器中打开", self.app.open_browser)
        self._menu_item(app_menu, "打开日志目录", self.app.open_logs)
        app_menu.DropDownItems.Add(WinForms.ToolStripSeparator())
        self._menu_item(app_menu, "退出", self.close)

        view_menu = WinForms.ToolStripMenuItem("视图(&V)")
        self._menu_item(view_menu, "放大", lambda: self.zoom(0.1), "Ctrl++")
        self._menu_item(view_menu, "缩小", lambda: self.zoom(-0.1), "Ctrl+-")
        self._menu_item(view_menu, "恢复默认", lambda: self.zoom(0), "")
        view_menu.DropDownItems.Add(WinForms.ToolStripSeparator())
        self._menu_item(view_menu, "全屏切换", self.toggle_fullscreen, "F11")
        if self.app.dev:
            view_menu.DropDownItems.Add(WinForms.ToolStripSeparator())
            self._menu_item(view_menu, "开发者工具", self.devtools, "F12")

        help_menu = WinForms.ToolStripMenuItem("帮助(&H)")
        self._menu_item(help_menu, "使用说明", self.help_doc)
        self._menu_item(help_menu, "关于 DualGuard", self.about)

        menu.Items.Add(app_menu)
        menu.Items.Add(view_menu)
        menu.Items.Add(help_menu)
        return menu

    def _build_status(self):
        status = WinForms.StatusStrip()
        status.SizingGrip = False
        status.Font = Font("Microsoft YaHei UI", 8.5)
        lbl_engine = WinForms.ToolStripStatusLabel("引擎：启动中")
        lbl_service = WinForms.ToolStripStatusLabel(f"服务：127.0.0.1:{BACKEND_PORT}")
        lbl_upstream = WinForms.ToolStripStatusLabel(f"上游：{UPSTREAM_PORT}")
        spacer = WinForms.ToolStripStatusLabel("")
        spacer.Spring = True
        lbl_ver = WinForms.ToolStripStatusLabel(f"v{APP_VERSION}")
        lbl_ver.ForeColor = Color.FromArgb(110, 128, 150)
        for item in (lbl_engine, lbl_service, lbl_upstream, spacer, lbl_ver):
            status.Items.Add(item)
        self.labels = {"engine": lbl_engine, "service": lbl_service, "upstream": lbl_upstream}
        return status

    # ---------- 事件 ----------
    def on_ready(self, sender, args):
        if not args.IsSuccess:
            self.app.fail("WebView2 初始化失败", str(args.InitializationException), "", False)
            return
        self.webview_ready = True
        self.core = sender.CoreWebView2
        try:
            settings = self.core.Settings
            settings.AreDevToolsEnabled = True
            settings.AreBrowserAcceleratorKeysEnabled = True
            settings.AreDefaultContextMenusEnabled = True
            settings.IsStatusBarEnabled = False
            settings.IsZoomControlEnabled = True
            settings.IsSwipeNavigationEnabled = False
            try:
                self.core.Profile.PreferredColorScheme = CoreWebView2PreferredColorScheme.Light
            except Exception:  # noqa: BLE001
                pass
        except Exception:  # noqa: BLE001
            log.exception("设置 WebView2 选项失败")

        self.core.PermissionRequested += self.on_permission
        self.core.NewWindowRequested += self.on_new_window
        self.core.DocumentTitleChanged += self.on_title
        self.core.ContainsFullScreenElementChanged += self.on_html_fullscreen
        self.core.WebMessageReceived += self.on_web_message

        self.core.NavigateToString(self.splash)
        self.app.log_line("桌面窗口已就绪")
        self.timer.Start()

    def on_permission(self, sender, args):
        try:
            uri = str(args.Uri or "")
            kind = args.PermissionKind
            allow_kind = kind in (
                CoreWebView2PermissionKind.Camera,
                CoreWebView2PermissionKind.Microphone,
            )
            if allow_kind and uri.startswith(BASE_URL):
                args.State = CoreWebView2PermissionState.Allow
                log.info("授权媒体设备：%s %s", kind, uri)
            else:
                args.State = CoreWebView2PermissionState.Deny
            args.Handled = True
        except Exception:  # noqa: BLE001
            log.exception("处理权限请求失败")

    def on_new_window(self, sender, args):
        try:
            uri = str(args.Uri or "")
            args.Handled = True
            if uri.startswith(BASE_URL):
                self.core.Navigate(uri)
            elif uri.startswith(("http://", "https://")):
                webbrowser.open(uri)
        except Exception:  # noqa: BLE001
            log.exception("处理新窗口请求失败")

    def on_title(self, sender, args):
        try:
            title = str(self.core.DocumentTitle or "").strip()
            self.form.Text = title if title else APP_NAME
        except Exception:  # noqa: BLE001
            pass

    def on_html_fullscreen(self, sender, args):
        try:
            if self.core.ContainsFullScreenElement:
                self.form.FormBorderStyle = FormBorderStyleNone
                self.form.WindowState = WinForms.FormWindowState.Maximized
                self.menu.Visible = False
                self.status.Visible = False
            elif not self.fullscreen:
                self.form.FormBorderStyle = WinForms.FormBorderStyle.Sizable
                self.form.WindowState = WinForms.FormWindowState.Normal
                self.menu.Visible = True
                self.status.Visible = True
        except Exception:  # noqa: BLE001
            pass

    def on_web_message(self, sender, args):
        try:
            data = json.loads(str(args.WebMessageAsJson))
        except Exception:  # noqa: BLE001
            return
        action = data.get("action")
        if action == "retry":
            self.app.retry()
        elif action == "skip":
            self.app.skip()
        elif action == "logs":
            self.app.open_logs()
        elif action == "quit":
            self.close()
        elif action == "ball_state":
            self._on_ball_state(data)

    def on_tick(self, sender, args):
        try:
            st = self.app.snapshot()
            if st["rev"] != self.last_rev:
                self.last_rev = st["rev"]
                if self.core is not None and not self.navigated:
                    script = "window.DG && window.DG.setState(%s);" % json.dumps(st, ensure_ascii=False)
                    self.core.ExecuteScriptAsync(script)
                self._update_status(st)
            if st.get("phase") == "ready" and not self.navigated and self.core is not None:
                self.navigated = True
                self.timer.Stop()
                self.core.Navigate(st.get("url") or INDEX_URL)
        except Exception:  # noqa: BLE001
            log.exception("界面刷新异常")

    def _update_status(self, st: dict) -> None:
        if not self.labels:
            return
        phase = st.get("phase")
        engine = {
            "checking": "引擎：检查环境",
            "upstream": "引擎：加载模型",
            "backend": "引擎：启动服务",
            "ready": "引擎：运行中",
            "error": "引擎：启动失败",
        }.get(phase, "引擎：启动中")
        self.labels["engine"].Text = engine
        steps = st.get("steps") or []
        state_label = {"wait": "等待", "run": "进行中", "ok": "就绪", "fail": "失败"}

        def hint_of(step: dict) -> str:
            return str(step.get("hint") or "") or state_label.get(step.get("state"), "")

        if len(steps) >= 3:
            self.labels["upstream"].Text = f"上游：{hint_of(steps[1])}"
            self.labels["service"].Text = f"服务：{hint_of(steps[2])}"
        if phase == "error":
            self.labels["engine"].ForeColor = Color.FromArgb(143, 0, 24)
        elif phase == "ready":
            self.labels["engine"].ForeColor = Color.FromArgb(21, 113, 78)
        else:
            self.labels["engine"].ForeColor = Color.FromArgb(30, 70, 120)

    # ---------- 动作 ----------
    def reload(self) -> None:
        if self.core is not None:
            self.core.Reload()

    def go_index(self) -> None:
        if self.core is not None:
            self.core.Navigate(INDEX_URL)
    def go_monitor(self) -> None:
        if self.core is not None:
            self.core.Navigate(MONITOR_URL)

    def zoom(self, delta: float) -> None:
        if self.core is None:
            return
        try:
            if delta == 0:
                self.core.ZoomFactor = 1.0
            else:
                self.core.ZoomFactor = max(0.5, min(2.0, float(self.core.ZoomFactor) + delta))
        except Exception:  # noqa: BLE001
            log.exception("缩放失败")

    def devtools(self) -> None:
        if self.core is not None:
            try:
                self.core.OpenDevToolsWindow()
            except Exception:  # noqa: BLE001
                pass

    def toggle_fullscreen(self) -> None:
        try:
            if not self.fullscreen:
                self.fullscreen = True
                self.menu.Visible = False
                self.status.Visible = False
                self.form.FormBorderStyle = FormBorderStyleNone
                self.form.WindowState = WinForms.FormWindowState.Maximized
            else:
                self.fullscreen = False
                self.form.FormBorderStyle = WinForms.FormBorderStyle.Sizable
                self.form.WindowState = WinForms.FormWindowState.Normal
                self.menu.Visible = True
                self.status.Visible = True
        except Exception:  # noqa: BLE001
            log.exception("全屏切换失败")

    def help_doc(self) -> None:
        candidates = [HERE / "桌面版使用说明.txt", HERE / "使用说明.txt", HERE / "GUI使用说明.txt"]
        for p in candidates:
            if p.is_file():
                try:
                    os.startfile(str(p))  # noqa: S606
                    return
                except Exception:  # noqa: BLE001
                    break
        self.about()

    def about(self) -> None:
        text = (
            f"{APP_NAME}  桌面版 v{APP_VERSION}\n\n"
            f"界面：WebView2 原生窗口（{webview2_version() or '未检测到版本'}）\n"
            f"服务：{BASE_URL}\n"
            f"上游：{UPSTREAM_BASE}\n\n"
            "登录账号：admin / Admin@2026（管理员）\n"
            "          analyst / User@2026（普通用户）\n\n"
            "关闭窗口会停止本次启动的本地服务与模型进程。"
        )
        WinForms.MessageBox.Show(text, f"关于 {APP_NAME}", WinForms.MessageBoxButtons.OK,
                                 WinForms.MessageBoxIcon.Information)

    def close(self) -> None:
        if self.form is not None:
            self.form.Close()

    # ---------- 窗口 ----------
    def on_form_closing(self, sender, args):
        if self.closing_done:
            return
        self.closing_done = True
        try:
            scale = self._dpi_scale() or 1.0
            maximized = self.form.WindowState == WinForms.FormWindowState.Maximized
            if maximized:
                client = self.form.RestoreBounds
                css_w = max(1000, int(client.Width / scale))
                css_h = max(640, int(client.Height / scale))
                x, y = client.X, client.Y
            else:
                client = self.form.ClientSize
                css_w = max(1000, int(client.Width / scale))
                css_h = max(640, int(client.Height / scale))
                x, y = self.form.Location.X, self.form.Location.Y
            self.app.save_geometry({"x": x, "y": y, "w": css_w, "h": css_h}, maximized)
        except Exception:  # noqa: BLE001
            pass
        try:
            if self.ball is not None:
                self.ball.destroy()
                self.ball = None
        except Exception:  # noqa: BLE001
            pass
        self.app.shutdown()

    # ---------- 悬浮球 ----------
    def _ball_scale(self) -> float:
        return self._dpi_scale() or 1.0

    def _ball_work(self):
        wa = WinForms.Screen.PrimaryScreen.WorkingArea
        return (int(wa.X), int(wa.Y), int(wa.Right), int(wa.Bottom))

    def _ensure_ball(self) -> bool:
        if self.ball is not None:
            return True
        try:
            import ball_ui
            import layered
            layered.set_environment(self._ball_scale(), self._ball_work())
            self.ball = ball_ui.BallUI(
                self._ball_scale(), self.on_ball_action,
                initial_pos=self.app.load_ball_pos(),
                on_pos_changed=self.app.save_ball_pos)
            self.ball.set_source(self.ball_source)
            return True
        except Exception:  # noqa: BLE001
            log.exception("悬浮球初始化失败")
            self.ball = None
            return False

    def _show_ball(self) -> None:
        if not self._ensure_ball():
            return
        if not self.ball.visible:
            self.ball.show()
        self.ball.set_source(self.ball_source)
        self.ball.set_monitoring(bool(self.ball_state.get("detecting")))
        if self.ball_state.get("detecting"):
            self.ball.set_risk(self.ball_state.get("level", "low"))

    def on_form_resize(self, sender, args) -> None:
        try:
            if self.form is None or not self._ball_armed:
                return
            if self.form.WindowState == WinForms.FormWindowState.Minimized:
                self._show_ball()
            elif self.ball is not None and self.ball.visible:
                self.ball.hide()
        except Exception:  # noqa: BLE001
            log.exception("悬浮球窗口联动失败")

    def _restore_window(self) -> None:
        if self.form.WindowState == WinForms.FormWindowState.Minimized:
            self.form.WindowState = WinForms.FormWindowState.Normal
        self.form.Show()
        self.form.Activate()

    def _run_js(self, script: str, gesture: bool = False) -> None:
        try:
            if self.core is None:
                return
            if gesture:
                params = json.dumps({"expression": script, "userGesture": True})
                self.core.CallDevToolsProtocolMethodAsync("Runtime.evaluate", params)
            else:
                self.core.ExecuteScriptAsync(script)
        except Exception:  # noqa: BLE001
            log.exception("执行页面脚本失败")

    def on_ball_action(self, action: str) -> None:
        try:
            detecting = bool(self.ball_state.get("detecting"))
            if action == "toggle":
                if detecting:
                    self._run_js("window.DGBall && window.DGBall.stop();")
                else:
                    self._run_js("window.DGBall.setSource('%s');" % self.ball_source)
                    if self.ball_source == "screen":
                        self._restore_window()
                        self._pending_screen = True
                        if self.ball is not None:
                            self.ball.toast("请在共享选择器中选择屏幕", 4.0)
                        self._start_screen_delayed()
                    else:
                        if self.ball is not None:
                            self.ball.toast("正在后台开启摄像头…", 3.0)
                        self._run_js(
                            "window.DGBall.startBackground('camera');",
                            gesture=True)
            elif action == "source":
                new = "camera" if self.ball_source == "screen" else "screen"
                self.ball_source = new
                self.app.save_ball_source(new)
                if self.ball is not None:
                    self.ball.set_source(new)
                    self.ball.toast("检测来源已切换为%s" % (
                        "屏幕共享" if new == "screen" else "摄像头"), 3.0)
                self._run_js("window.DGBall.setSource('%s');" % new)
                if detecting:
                    self._run_js("window.DGBall.stopAll();")
                    self.ball_state["detecting"] = False
                    if self.ball is not None:
                        self.ball.set_monitoring(False)
            elif action == "monitor":
                self._restore_window()
                self.go_monitor()
            elif action == "hide":
                if self.ball is not None:
                    self.ball.hide()
        except Exception:  # noqa: BLE001
            log.exception("悬浮球动作失败：%s", action)

    def _start_screen_delayed(self) -> None:
        try:
            if self._screen_timer is not None:
                self._screen_timer.Stop()
                self._screen_timer = None
            timer = WinForms.Timer()
            timer.Interval = 450

            def on_tick(sender, args):
                try:
                    timer.Stop()
                except Exception:  # noqa: BLE001
                    pass
                self._screen_timer = None
                self._run_js("window.DGBall.startBackground('screen');", gesture=True)

            timer.Tick += on_tick
            self._screen_timer = timer
            timer.Start()
        except Exception:  # noqa: BLE001
            log.exception("启动屏幕共享失败")
            self._run_js("window.DGBall.startBackground('screen');", gesture=True)

    def _on_ball_state(self, data: dict) -> None:
        stream = bool(data.get("stream"))
        detecting = bool(data.get("detecting"))
        level = data.get("level")
        level = level if level in ("low", "grey", "high") else "low"
        prev_det = bool(self.ball_state.get("detecting"))
        prev_level = self.ball_state.get("level", "low")
        self.ball_state = {"stream": stream, "detecting": detecting, "level": level}
        err = bool(data.get("streamError"))
        if err and not detecting and not self._ball_err_shown:
            self._ball_err_shown = True
            if self.ball is not None:
                self.ball.toast("无法开启摄像头，请打开监控台检查", 4.0)
        elif not err:
            self._ball_err_shown = False
        if self._pending_screen:
            if detecting:
                self._pending_screen = False
                self._auto_minimize = True
            elif err:
                self._pending_screen = False
                self._auto_minimize = False
        if self._auto_minimize and detecting:
            self._auto_minimize = False
            try:
                self.form.WindowState = WinForms.FormWindowState.Minimized
            except Exception:  # noqa: BLE001
                pass
        if self.ball is None or (detecting == prev_det and level == prev_level):
            return
        if detecting:
            self.ball.set_monitoring(True)
            self.ball.set_risk(level)
        else:
            self.ball.set_monitoring(False)
        log.info("悬浮球状态：%s · level=%s", "监测中" if detecting else "已停止", level)

    def _apply_geometry(self) -> None:
        scale = self._dpi_scale()
        work = WinForms.Screen.PrimaryScreen.WorkingArea
        geo = self.app.load_geometry()
        min_w, min_h = int(1000 * scale), int(640 * scale)
        self.form.MinimumSize = Size(min_w, min_h)

        if geo:
            rect = geo.get("rect") or {}
            try:
                w = max(min_w, int(float(rect.get("w", 0)) * scale))
                h = max(min_h, int(float(rect.get("h", 0)) * scale))
                x = int(rect.get("x", 0))
                y = int(rect.get("y", 0))
                w = min(w, int(work.Width * 0.94))
                h = min(h, int(work.Height * 0.94))
                off_screen = (
                    x < work.X - 40 or y < work.Y - 40
                    or x + w > work.Right + 40 or y + h > work.Bottom + 40
                )
                if off_screen:
                    geo = None
                else:
                    self.form.StartPosition = WinForms.FormStartPosition.Manual
                    self.form.ClientSize = Size(w, h)
                    self.form.Location = Point(max(work.X, x), max(work.Y, y))
                    if geo.get("maximized"):
                        self.form.WindowState = WinForms.FormWindowState.Maximized
                    log.info("恢复窗口：%sx%s 物理像素 @ %s,%s（DPI %.0f%%）",
                             w, h, max(work.X, x), max(work.Y, y), scale * 100)
                    return
            except Exception:  # noqa: BLE001
                geo = None

        # 默认按 CSS 像素 1400×880 设计，换算到物理像素后不超过工作区 94%
        css_w, css_h = 1400, 880
        w = min(int(css_w * scale), int(work.Width * 0.94))
        h = min(int(css_h * scale), int(work.Height * 0.94))
        self.form.StartPosition = WinForms.FormStartPosition.Manual
        self.form.ClientSize = Size(w, h)
        self.form.Location = Point(
            work.X + (work.Width - self.form.Width) // 2,
            work.Y + (work.Height - self.form.Height) // 2,
        )
        log.info("默认窗口：%sx%s 物理像素（DPI %.0f%%）", w, h, scale * 100)

    def _dpi_scale(self) -> float:
        try:
            dpi = int(ctypes.windll.user32.GetDpiForSystem())
            if dpi > 0:
                return dpi / 96.0
        except Exception:  # noqa: BLE001
            pass
        return 1.0

    def _run(self) -> None:
        try:
            self._run_inner()
        except Exception as e:  # noqa: BLE001
            log.exception("窗口初始化失败")
            msgbox(f"窗口初始化失败：\n{type(e).__name__}: {e}\n\n详见 logs\\desktop.log", APP_NAME)

    def _run_inner(self) -> None:
        Application.EnableVisualStyles()
        Application.SetCompatibleTextRenderingDefault(False)
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:  # noqa: BLE001
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:  # noqa: BLE001
                pass

        form = WinForms.Form()
        form.Text = APP_NAME
        form.MinimumSize = Size(1080, 680)
        form.BackColor = Color.FromArgb(246, 249, 255)
        form.AutoScaleMode = getattr(WinForms.AutoScaleMode, "None")
        form.KeyPreview = True
        icon = self._icon()
        if icon is not None:
            form.Icon = icon
        self.form = form
        self._apply_geometry()

        self.menu = self._build_menu()
        form.MainMenuStrip = self.menu
        form.Controls.Add(self.menu)
        self.status = self._build_status()
        form.Controls.Add(self.status)

        splash_path = resource_path("ui/splash.html")
        self.splash = splash_path.read_text("utf-8") if splash_path.is_file() else (
            "<html><body style='font-family:Microsoft YaHei UI;background:#eef4fd'>"
            "<h2 style='padding:40px'>DualGuard 正在启动…</h2></body></html>"
        )

        props = CoreWebView2CreationProperties()
        props.UserDataFolder = str(WEBVIEW_DATA)
        props.AdditionalBrowserArguments = (
            "--disable-features=ElasticOverscroll,CalculateNativeWinOcclusion"
            " --disable-background-timer-throttling"
            " --disable-renderer-backgrounding"
            " --disable-backgrounding-occluded-windows"
            " --enable-usermedia-screen-capturing"
        )
        if self.app.dev:
            props.AdditionalBrowserArguments += " --remote-debugging-port=9222"
        web = WebView2()
        web.CreationProperties = props
        web.Dock = WinForms.DockStyle.Fill
        web.DefaultBackgroundColor = Color.FromArgb(246, 249, 255)
        web.CoreWebView2InitializationCompleted += self.on_ready
        self.web = web
        form.Controls.Add(web)
        form.Controls.SetChildIndex(web, 1)

        self.timer = WinForms.Timer()
        self.timer.Interval = 350
        self.timer.Tick += self.on_tick

        form.FormClosing += self.on_form_closing
        form.Resize += self.on_form_resize
        form.Shown += lambda s, e: self._on_shown()

        def thread_exception(sender, args):
            log.exception("UI 线程异常：%s", args.Exception)
            WinForms.MessageBox.Show(str(args.Exception), "DualGuard 错误",
                                     WinForms.MessageBoxButtons.OK, WinForms.MessageBoxIcon.Error)

        try:
            from System.Threading import ThreadExceptionEventHandler  # noqa: F401
            Application.ThreadException += thread_exception
        except Exception:  # noqa: BLE001
            pass

        Application.Run(form)

    def _on_shown(self) -> None:
        if not self.webview_ready:
            try:
                self.web.EnsureCoreWebView2Async(None)
            except Exception as e:  # noqa: BLE001
                log.exception("WebView2 初始化调用失败")
                self.app.fail("WebView2 初始化失败", str(e), "", False)
                return
        self.app.start_bootstrap(skip_upstream=self.app.force_skip_upstream)
        self._ball_armed = True

    def run(self) -> None:
        t = Thread(ThreadStart(self._run))
        t.SetApartmentState(ApartmentState.STA)
        t.Start()
        t.Join()


# ---------------------------------------------------------------- 入口

def activate_existing(pid: int) -> bool:
    handles = []
    user32 = ctypes.windll.user32
    proc_id = ctypes.c_ulong()

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def callback(hwnd, lparam):
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(proc_id))
        if proc_id.value == pid and user32.IsWindowVisible(hwnd):
            handles.append(hwnd)
        return True

    user32.EnumWindows(callback, 0)
    if not handles:
        return False
    hwnd = handles[0]
    user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    user32.SetForegroundWindow(hwnd)
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=APP_NAME)
    parser.add_argument("--dev", action="store_true", help="打开开发者工具（调试）")
    parser.add_argument("--skip-upstream", action="store_true", help="不启动上游模型")
    parser.add_argument("--monitor", action="store_true", help="跳过登录页，直接进入监控台")
    args = parser.parse_args(argv)

    setup_logging()
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except Exception:  # noqa: BLE001
        pass

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    mutex = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        instance = APP_DATA / "instance.json"
        try:
            pid = int(json.loads(instance.read_text("utf-8")).get("pid", 0))
        except Exception:  # noqa: BLE001
            pid = 0
        if not (pid and activate_existing(pid)):
            msgbox("DualGuard 已经在运行，请在任务栏切换窗口。", APP_NAME, 0x40)
        return 0

    try:
        APP_DATA.mkdir(parents=True, exist_ok=True)
        (APP_DATA / "instance.json").write_text(json.dumps({"pid": os.getpid()}), "utf-8")
    except Exception:  # noqa: BLE001
        pass

    try:
        err = load_dotnet()
        if err:
            msgbox(err, APP_NAME)
            return 1
        version = webview2_version()
        if not version:
            msgbox(
                "未检测到 Microsoft Edge WebView2 运行时。\n\n"
                "请安装 WebView2 Runtime 后重试：\n"
                "https://developer.microsoft.com/microsoft-edge/webview2/",
                APP_NAME,
            )
            return 1
        log.info("DualGuard %s 启动，WebView2 %s，目录 %s", APP_VERSION, version, HERE)

        app = DesktopApp(dev=args.dev, skip_upstream=args.skip_upstream,
                         start_url=MONITOR_URL if args.monitor else INDEX_URL)
        host = UiHost(app)
        app.ui = host
        host.run()
        return 0
    finally:
        try:
            kernel32.ReleaseMutex(mutex)
        except Exception:  # noqa: BLE001
            pass


if __name__ == "__main__":
    raise SystemExit(main())
