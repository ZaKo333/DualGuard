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
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE.parent                      # 素材与源码
OUT = SRC / "out"
OUT.mkdir(exist_ok=True)

# list_windows() 要 `from tools.probe_windows import enum_windows`，
# 直接 `python tools\capture_host.py` 起时 sys.path[0] 是 tools\ 本身，import 会挂
# （表现为 /capture/windows 返回 500、页面下拉显示"没有可抓的窗口"）。
# 这里自己把 素材与源码 塞进 sys.path，不依赖 launcher 传 PYTHONPATH。
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

# 桌面/任务栏/输入法这类窗口抓了没意义
SKIP_CLS = {"Progman", "WorkerW", "Shell_TrayWnd", "Windows.UI.Core.CoreWindow", "IME"}
MAX_WINDOWS = 40


def _log(msg: str) -> None:
    print(f"[capture-host] {msg}", flush=True)


def _is_meeting(title: str, exe: str) -> bool:
    t = (title or "").lower()
    e = (exe or "").lower()
    return ("腾讯会议" in t or "wemeet" in e or "tencent meeting" in t
            or "钉钉" in t or "zoom" in t)


def list_windows() -> list[dict]:
    from tools.probe_windows import enum_windows

    wins = [w for w in enum_windows()
            if getattr(w, "cls", "") not in SKIP_CLS and (w.title or "").strip()]
    wins.sort(key=lambda w: -w.area)
    wins.sort(key=lambda w: _is_meeting(w.title, w.exe), reverse=True)
    return [{"hwnd": int(w.hwnd), "title": (w.title or "")[:80], "exe": w.exe,
             "width": int(w.width), "height": int(w.height),
             "meeting": _is_meeting(w.title, w.exe)} for w in wins[:MAX_WINDOWS]]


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


class Capture:
    """只管一个子进程；同一时刻只允许一路采集。"""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.proc: subprocess.Popen | None = None
        self.hwnd = 0
        self.title = ""
        self.started = 0.0
        self.log_path: Path | None = None
        # 页面里那块「实时画面」到底接上没有：由 capture-preview.js 回报
        self.preview: dict = {}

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
                 "returncode": (None if alive or self.proc is None else self.proc.returncode)}
        tail = []
        if self.log_path and self.log_path.exists():
            try:
                tail = self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-8:]
            except OSError:
                tail = []
        d["log_tail"] = tail
        d["preview"] = dict(self.preview)
        return d

    def start(self, hwnd: int, title: str) -> dict:
        if self.running():
            return {"ok": False, "error": "已经在采了，先停再起", **self.state()}
        if not hwnd:
            return {"ok": False, "error": "没给 hwnd"}
        ts = time.strftime("%H%M%S")
        self.log_path = OUT / f"capture_{ts}.log"
        # 注意：--i-consent 是 ui.py 的参数，app.py（headless）不认；headless 没有界面也不需要弹窗
        cmd = [_python(), "-m", "client.app", "--headless", "--hwnd", str(hwnd)]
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
            pid = self.proc.pid
        _log(f"采集启动 pid={pid} hwnd={hwnd} {title!r} log={self.log_path.name}")
        time.sleep(1.2)                      # 给它时间连上 WS，状态查询才有意义
        st = self.state()
        if not st["running"]:
            st["hint"] = f"启动后立刻退出了，看 {self.log_path}"
        return {"ok": st["running"], **st}

    def stop(self) -> dict:
        with self.lock:
            p = self.proc
        if p is None or p.poll() is not None:
            return {"ok": True, "note": "本来就没在采", **self.state()}
        try:
            subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"],
                           capture_output=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            p.terminate()
        try:
            p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            p.kill()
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
            if not hwnd and title:
                hit = [w for w in list_windows() if title.lower() in w["title"].lower()]
                if not hit:
                    self._send(404, {"ok": False, "error": f"没有标题含「{title}」的窗口"})
                    return
                hwnd, title = hit[0]["hwnd"], hit[0]["title"]
            self._send(200, CAP.start(hwnd, title))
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
