"""单窗口服务宿主 —— 把上游 / 活体 / 我们自己的服务端塞进一个命令行窗口。

为什么需要它：原先 `start_all.bat` 用 `start /MIN` 起三个窗口，任务栏三个黑框、
日志各写各的文件，出问题得逐个翻。这个脚本用同一条控制台输出带前缀地合并
三路日志，Ctrl+C 一次全停。

用法：
    python tools\\svc_host.py            启动全部（默认跳过已停用的活体服务）
    python tools\\svc_host.py --with-liveness   连活体服务一起起（回归测试用）

约定：
- 子进程一律 CREATE_NO_WINDOW：它们自己不该再弹窗口，输出全部汇到这里；
- 上游没起来就不启我们自己的服务端（服务端启动时会探 /api/health 并缓存结论，
  探早了会一直显示"未接入"）；
- 端口已经有人监听时跳过对应服务，不重复起；
- Ctrl+C / 关窗口：terminate → 3 秒后 kill。
"""

from __future__ import annotations

import argparse
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent          # 程序
PROJECT = ROOT.parent
LOGDIR = ROOT / "out"

CREATE_NO_WINDOW = 0x08000000
ANSI = {
    "up": "\x1b[36m",      # 青：上游
    "live": "\x1b[35m",    # 紫：活体
    "ours": "\x1b[32m",    # 绿：我们
    "host": "\x1b[37m",
    "warn": "\x1b[33m",
    "err": "\x1b[31m",
    "dim": "\x1b[90m",
    "off": "\x1b[0m",
}
USE_COLOR = False


def c(text: str, key: str) -> str:
    return f"{ANSI[key]}{text}{ANSI['off']}" if USE_COLOR else text


def enable_ansi() -> None:
    """Windows 10+ 的控制台默认不解析 ANSI，得显式打开 VT 处理。"""
    global USE_COLOR
    try:
        import ctypes

        k = ctypes.windll.kernel32
        h = k.GetStdHandle(-11)
        mode = ctypes.c_uint32()
        if k.GetConsoleMode(h, ctypes.byref(mode)):
            k.SetConsoleMode(h, mode.value | 0x0004)
            USE_COLOR = True
    except Exception:
        USE_COLOR = False


def say(msg: str, key: str = "host") -> None:
    print(f"{c(time.strftime('%H:%M:%S'), 'dim')} {c('[' + key + ']', key):<22} {msg}", flush=True)


def set_console_title(title: str = "声影鉴真 - 服务（单窗口）") -> None:
    """由 exe 拉起时控制台标题默认是解释器路径，看着像"弹了个黑窗"，改成能认的名字。"""
    try:
        import ctypes

        ctypes.windll.kernel32.SetConsoleTitleW(title)
    except Exception:
        pass


def _read_bat(path: Path) -> dict[str, str]:
    """解析我们自己的 .bat：只认 `set "K=V"` 与 `set K=V`，忽略注释和其它行。"""
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for raw in path.read_text(encoding="gbk", errors="replace").splitlines():
        line = raw.strip()
        if not line.lower().startswith("set "):
            continue
        body = line[4:].strip()
        if body.startswith('"'):
            body = body[1:]
            end = body.find('"')
            body = body[:end] if end >= 0 else body
        if "=" not in body:
            continue
        k, v = body.split("=", 1)
        k = k.strip()
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k or ""):
            out[k] = v.strip()
    return out


def port_open(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket() as s:
        s.settimeout(0.4)
        return s.connect_ex((host, int(port))) == 0


def http_ready(url: str, key: str, timeout: float = 2.0) -> bool:
    """上游用 X-API-Key，我们自己的服务端用 Bearer——两种都带上，谁认哪个都行。

    只要回了 200 就算真就绪；403 说明进程活着但 key 不对，这不能算 ready，
    否则用户会看到"就绪"却拿不到任何结论。
    """
    headers = {"X-API-Key": key, "Authorization": f"Bearer {key}"} if key else {}
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return 200 <= r.status < 300
    except urllib.error.HTTPError as exc:
        return 200 <= exc.code < 300
    except Exception:
        return False


class Svc:
    def __init__(self, name: str, key: str, cwd: Path, argv: list[str], env: dict[str, str], logfile: str):
        self.name, self.key, self.cwd, self.argv = name, key, cwd, argv
        self.env = {**os.environ, **env}
        self.logfile = LOGDIR / logfile
        self.proc: subprocess.Popen | None = None

    def start(self) -> None:
        self.logfile.parent.mkdir(parents=True, exist_ok=True)
        say(f"启动 {self.name}  ({' '.join(Path(p).name if i == 0 else p for i, p in enumerate(self.argv))})", self.key)
        self.proc = subprocess.Popen(
            self.argv,
            cwd=str(self.cwd),
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
            creationflags=CREATE_NO_WINDOW,
        )
        threading.Thread(target=self._pump, daemon=True, name=f"pump-{self.key}").start()

    def _pump(self) -> None:
        """把子进程输出逐行贴到本窗口，同时落一份到 out\\svc_*.log 便于事后 grep。"""
        fh = open(self.logfile, "ab", buffering=0)
        assert self.proc and self.proc.stdout
        for raw in iter(self.proc.stdout.readline, b""):
            # 上游/uvicorn 都写 UTF-8；某些 Windows 库会吐 GBK。先按 UTF-8 解，
            # 解不动再退 GBK——顺序反了中文日志会变成"鎵 閴存潈澶辫触"这种乱码。
            try:
                line = raw.decode("utf-8").rstrip("\r\n")
            except UnicodeDecodeError:
                line = raw.decode("gbk", errors="replace").rstrip("\r\n")
            if not line.strip():
                continue
            fh.write(raw)
            print(f"{c(time.strftime('%H:%M:%S'), 'dim')} {c('[' + self.key + ']', self.key):<22} {line}", flush=True)
        fh.close()

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def stop(self, grace: float = 3.0) -> None:
        if not self.alive():
            return
        assert self.proc
        self.proc.terminate()
        try:
            self.proc.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            try:
                self.proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass


def build_services(args: argparse.Namespace) -> tuple[list[Svc], dict[str, str]]:
    backend = _read_bat(ROOT / "configs" / "backend.bat")
    # backend.bat 里写的是 %~dp0..\..\鉴真模型\…（相对路径，换机也不指向开发机 junction），
    # 这里按 bat 的规矩把它展开成绝对路径再当路径用。
    for _k, _v in list(backend.items()):
        if isinstance(_v, str) and "%~dp0" in _v:
            backend[_k] = _v.replace("%~dp0", str(ROOT / "configs") + "\\")
            backend[_k] = os.path.normpath(backend[_k])
    secrets = _read_bat(ROOT / "secrets.bat")
    profile = backend.get("PROFILE_ID", "?")
    suite = Path(backend.get("SUITE", str(PROJECT / "鉴真模型")))
    # 第五轮 N8：backend.bat 里的 SUITE 是开发机的 junction（C:\rh-suite2）。
    # 测试机上没这个路径，这里不兜底就会出现「上游代码不存在」→ :20091 起不来。
    # 找不到 app.py 就退回包里自带的套件（与 launch_all.cfg() 的产品包模式同一口径）。
    if not (suite / "rh-ai-detector" / "app.py").is_file():
        _bundled = ROOT.parent / "鉴真模型" / "RealHuman-Detection-Suite-v2.1" / "RealHuman-Detection-Suite"
        if not (_bundled / "rh-ai-detector" / "app.py").is_file():
            _bundled = ROOT / "鉴真模型" / "RealHuman-Detection-Suite-v2.1" / "RealHuman-Detection-Suite"
        if (_bundled / "rh-ai-detector" / "app.py").is_file():
            print(f"[suite] backend.bat 的 SUITE 走不通（{suite}）→ 用包内的 {_bundled}", flush=True)
            suite = _bundled
    # shim 原来跟着 v2.0 套件目录放，2026-12-01 删掉 v2.0 后挪进源码树——
    # 它服务的是**对方两个服务**（都用 resource.getrusage），跟哪一套权重无关。
    shim = ROOT / "_windows_shim"

    # 兜底默认值必须与 configs/backend.bat、configs/server.yaml 一致（v2.1 = 2009x）。
    # 2026-12-01 之前这里是 10091/10090：backend.bat 丢了或没读到 PORT_FACE 时，
    # 上游起在 20091、服务端连 10091，表现就是"复核超时"的假停摆。
    port_face = int(backend.get("PORT_FACE", "20091"))
    port_live = int(backend.get("PORT_LIVE", "20090"))
    port_voice = port_face if backend.get("SINGLE_UPSTREAM", "1") != "0" else int(backend.get("PORT_VOICE", "20092"))
    port_ours = int(backend.get("PORT_OURS", "8000"))

    # secrets.bat 里只保证有 PY（=shenying 环境）；上游跑在 rhai 环境，不能用同一个解释器
    # ——用错了会得到 ModuleNotFoundError: No module named 'flask'，而这一步很容易被
    # "等待上游 180 秒"掩盖成"模型加载慢"。
    # 发行包自带解释器优先：包里的 secrets.bat 是打包那台机器的绝对路径，
    # 换机器跑 05-启动服务.bat / 程序\start_all.bat 会直接找不到 python
    # （12-11 现场 P0-1/P0-2）。这里先认包内 运行环境\python311\python.exe。
    bundled = ROOT.parent / "运行环境" / "python311" / "python.exe"
    bundled_py = str(bundled) if bundled.exists() else ""
    RH_PY_DEFAULT = Path.home() / ".conda" / "envs" / "rhai" / "python.exe"
    py_sy = bundled_py or secrets.get("PY_SY") or secrets.get("PY") or str(Path.home() / ".conda/envs/shenying/python.exe")
    py_rhai = bundled_py or secrets.get("PY_RHAI") or (str(RH_PY_DEFAULT) if RH_PY_DEFAULT.exists() else "")

    token = secrets.get("SHENYING_TOKEN", "dev-token")
    key = secrets.get("SHENYING_RECHECK_KEY", "")
    akey = secrets.get("SHENYING_AUDIO_RECHECK_KEY", key)
    lkey = secrets.get("SHENYING_LIVENESS_KEY", "")

    common = {"PYTHONPATH": str(shim), "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1",
              # 挡掉用户级 site-packages 里的旧 fastapi/starlette（第五轮 N3）
              "PYTHONNOUSERSITE": "1"}

    # 上游是 torch 推理：不设上限时它按"硬件线程数"开并行区（24 核机器 = 24 线程），
    # 一次 cascade 就把整机 CPU 顶到 80%+，用户会以为程序失控。这里三处一起限：
    #   RHAI_INTRA_THREADS 上游自己读的算子内并行数；
    #   OMP/MKL/OPENBLAS  torch 后端真正看的线程数（只设 RHAI_* 不管用）。
    # 4 线程实测单轮 1.4s → 2.0s，但峰值从 25% 降到 ~10%，界面判定的节奏完全够用。
    up_threads = str(backend.get("UPSTREAM_THREADS") or secrets.get("UPSTREAM_THREADS") or "4")
    with_threads = {
        **common,
        "RHAI_INTRA_THREADS": up_threads,
        "OMP_NUM_THREADS": up_threads,
        "MKL_NUM_THREADS": up_threads,
        "OPENBLAS_NUM_THREADS": up_threads,
        "NUMEXPR_NUM_THREADS": up_threads,
    }
    svcs: list[Svc] = []

    det = suite / "rh-ai-detector"
    if port_open(port_face):
        say(f"上游已占用 {port_face}，跳过（先 04-停止服务.bat 再启动可换配置）", "warn")
    elif not py_rhai:
        say("找不到 rhai 环境的 python（secrets.bat 缺 PY_RHAI，默认路径也不在），上游无法启动", "err")
    elif not (det / "app.py").exists():
        say(f"找不到上游套件：{det}", "err")
    else:
        svcs.append(Svc(
            "上游 rh-ai-detector（视觉+音频）", "up", det, [py_rhai, "app.py"],
            {**with_threads, "RHAI_API_KEY": key, "RHAI_PORT": str(port_face),
             # 上游的判定线：默认 0.90（v2.1 出厂值），从 secrets.bat 可覆盖，
             # 用于做 0.90 vs 0.942 的对照实验，不必改上游源码。
             **({"RHAI_HEAVY_THRESHOLD": str(secrets.get("RHAI_HEAVY_THRESHOLD"))}
                if secrets.get("RHAI_HEAVY_THRESHOLD") else {})},
            "svc_genD.log",
        ))

    # 采集控制口 :8770 —— 页面「开始采集」靠它。原来 03-启动服务 只起上游+服务端，
    # 用户按 README 走「03 然后用浏览器看页面」，点开始采集必然 404（12-11 现场）。
    port_cap = int(backend.get("PORT_CAPTURE", "8770"))
    if not port_open(port_cap):
        svcs.append(Svc(
            "采集控制口（:8770）", "cap", ROOT, [py_sy, str(ROOT / "tools" / "capture_host.py")],
            {**common}, "capture_host.log",
        ))

    if args.with_liveness and not port_open(port_live) and (suite / "h5-realhuman" / "app.py").exists():
        svcs.append(Svc(
            "活体 h5-realhuman", "live", suite / "h5-realhuman", [py_rhai, "app.py"],
            {**common, "RH_API_KEY": lkey, "RH_PORT": str(port_live)},
            "svc_live.log",
        ))

    return svcs, {
        "profile": profile, "port_face": str(port_face), "port_voice": str(port_voice),
        "port_live": str(port_live), "port_ours": str(port_ours),
        "token": token, "key": key, "akey": akey, "py_sy": py_sy,
    }


def wait_for(fn, what: str, limit_s: float, key: str = "host", svcs: list[Svc] | None = None) -> bool:
    """等就绪。子进程中途死掉就立刻报错——否则一个 import 错误会被伪装成"模型加载慢"。"""
    t0 = time.time()
    tick = 0
    while time.time() - t0 < limit_s:
        for s in svcs or []:
            if not s.alive():
                say(f"{s.name} 启动后立刻退出了（code={s.proc.returncode if s.proc else '?'}），"
                    f"看上面对应的报错行；日志：{s.logfile}", "err")
                return False
        if fn():
            say(f"{what} 就绪（{time.time() - t0:.0f}s）", key)
            return True
        tick += 1
        if tick % 6 == 0:
            say(f"等待 {what} … {time.time() - t0:.0f}s / {limit_s:.0f}s", "dim")
        time.sleep(1.0)
    say(f"{what} 超时（{limit_s:.0f}s）", "err")
    return False


def _pid_alive(pid: int) -> bool:
    try:
        import ctypes

        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))  # QUERY_LIMITED_INFORMATION
        if not h:
            return False
        ctypes.windll.kernel32.CloseHandle(h)
        return True
    except Exception:
        return False


def _proc_created(pid: int) -> int:
    """进程创建时间（FILETIME 整数）。用来识破"pid 被系统复用"。

    2026-12-01 真事故：上一轮的 svc_host 已退出，pid 文件里的号被别的进程复用，
    `_pid_alive()` 说"活着"，于是所有新窗口都拒绝启动、8000 再也起不来。
    光看 pid 存在不够，必须看"这个 pid 是不是当初那个进程"。
    """
    try:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, int(pid))
        if not h:
            return 0
        try:
            c, e, k, u = (wintypes.FILETIME() for _ in range(4))
            if not k32.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e),
                                       ctypes.byref(k), ctypes.byref(u)):
                return 0
            return (c.dwHighDateTime << 32) | c.dwLowDateTime
        finally:
            k32.CloseHandle(h)
    except Exception:
        return 0


LOCK = LOGDIR / ".svc_host.pid"


def _read_lock() -> tuple[int, int]:
    """pid 文件格式：`<pid> <created_filetime>`（老格式只有 pid，按 0 处理）。"""
    try:
        parts = (LOCK.read_text(encoding="utf-8").strip() or "").split()
        return (int(parts[0]), int(parts[1]) if len(parts) > 1 else 0)
    except Exception:
        return (0, 0)


def acquire_lock() -> bool:
    """只允许一个服务窗口：两个 svc_host 会抢端口，第二个还会把自己当成"被外部杀掉"。"""
    LOGDIR.mkdir(parents=True, exist_ok=True)
    if LOCK.exists():
        old, old_created = _read_lock()
        alive = bool(old) and old != os.getpid() and _pid_alive(old)
        same = alive and old_created and _proc_created(old) == old_created
        if alive and (same or not old_created):
            say(f"已经有一个服务窗口在运行（pid {old}），本窗口退出以免抢端口", "warn")
            return False
        if alive:
            say(f"pid 文件里的 {old} 已被别的进程复用（创建时间对不上），按陈旧锁处理", "warn")
    mine = _proc_created(os.getpid())
    LOCK.write_text(f"{os.getpid()} {mine}", encoding="utf-8")
    return True


def release_lock() -> None:
    try:
        if LOCK.exists() and LOCK.read_text(encoding="utf-8").strip() == str(os.getpid()):
            LOCK.unlink()
    except Exception:
        pass


def main() -> int:
    ap = argparse.ArgumentParser(description="单窗口启动全部服务")
    ap.add_argument("--with-liveness", action="store_true", help="连活体服务一起起（已停用，仅回归用）")
    args = ap.parse_args()

    enable_ansi()
    set_console_title()
    if not acquire_lock():
        # 这里以前直接 return 0：用户双击 03 看到窗口一闪就没了，什么提示都没留下
        say("本窗口不启动任何服务。若确认没有别的服务窗口在跑，删掉 程序\\out\\.svc_host.pid 再试，", "warn")
        say("或者先跑 04-停止服务.bat 清干净。", "warn")
        return 2
    svcs, cfg = build_services(args)
    say(f"后端档案 {cfg['profile']} · 上游 {cfg['port_face']} · 服务端 {cfg['port_ours']}"
        + (f" · 活体 {cfg['port_live']}" if args.with_liveness else ""), "host")
    print(c("─" * 96, "dim"), flush=True)

    for s in svcs:
        s.start()


    try:
        if svcs and any(s.key == "up" for s in svcs):
            if not wait_for(lambda: http_ready(f"http://127.0.0.1:{cfg['port_face']}/api/health", cfg["key"]),
                            "上游模型（2.4GB 权重，冷启 30~90s）", 180, svcs=svcs):
                return 2

        if not port_open(int(cfg["port_ours"])):
            svcs.append(Svc(
                "声影鉴真服务端", "ours", ROOT, [cfg["py_sy"], "-m", "uvicorn", "server.api.main:app",
                                              "--host", "127.0.0.1", "--port", cfg["port_ours"], "--log-level", "warning"],
                {"SHENYING_TOKEN": cfg["token"], "SHENYING_FACE_BACKEND": "recheck",
                 # 发行包瘦身布局：模型的整脸生成特征只保留 dist 下那一份（省 1.13GB）。
                 # 03 用源码模式起服务端时，直接把 SHENYING_MODELS 指过去，
                 # 不必依赖代码里那一串候选——4号 在包内实测过 generated_available=False（12-11）。
                 **({"SHENYING_MODELS": str(ROOT / "dist" / "ShenYingServer" / "models")}
                    if (not os.environ.get("SHENYING_MODELS")
                        and not (ROOT / "models").exists()
                        and (ROOT / "dist" / "ShenYingServer" / "models").exists()) else {}),
                 "SHENYING_RECHECK_URL": f"http://127.0.0.1:{cfg['port_face']}", "SHENYING_RECHECK_KEY": cfg["key"],
                 "SHENYING_AUDIO_RECHECK_URL": f"http://127.0.0.1:{cfg['port_voice']}", "SHENYING_AUDIO_RECHECK_KEY": cfg["akey"]},
                "svc_ours.log",
            ))
            svcs[-1].start()
            if not wait_for(lambda: http_ready(f"http://127.0.0.1:{cfg['port_ours']}/api/sessions", cfg["token"]),
                            "我们的服务端", 90, "ours", svcs=[svcs[-1]]):
                return 2

        print(c("─" * 96, "dim"), flush=True)
        say(f"全部就绪 → 客户端连 ws://127.0.0.1:{cfg['port_ours']}/ws/session", "host")
        say("现在可以打开客户端；本窗口保留日志，Ctrl+C 停止全部服务", "host")
        reported: set[str] = set()
        while True:
            for s in svcs:
                if not s.alive() and s.key not in reported:
                    reported.add(s.key)
                    say(f"{s.name} 已退出（code={s.proc.returncode if s.proc else '?'}）"
                        f"，日志：{s.logfile}", "err")
            if svcs and len(reported) == len(svcs):
                say("全部服务都已退出，本窗口结束。重新启动请再运行 03-启动服务.bat", "warn")
                break
            time.sleep(2.0)
    except KeyboardInterrupt:
        say("收到 Ctrl+C，正在停止…", "warn")
    finally:
        for s in reversed(svcs):
            s.stop()
        release_lock()
        say("已全部停止", "host")
    return 0


if __name__ == "__main__":
    sys.exit(main())
