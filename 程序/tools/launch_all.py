"""一键启动：上游鉴真(20091) + 服务端(8000) + 采集控制口(8770) + 桌宠 + 球 + Electron 桌面壳。

设计原则
--------
1. **变量只有一个来源**：`configs/backend.bat`（端口/解释器/套件路径）与 `secrets.bat`（key）。
   本脚本不复制一份默认值，避免"编排的端口和 start_all 的端口不一样"。
2. **幂等**：端口已 LISTEN 就跳过，不重复起进程；重复双击只会把已有的那套复用起来。
3. **可拆**：`--only upstream|server|shell` 只起一件，`--manual` 只打印命令不执行
   （演示时想逐个进程手动起、自己指着屏幕讲"这是模型进程、这是 API"，就用这个模式）。
4. **收尾**：默认只结束"本脚本起的"进程；已经开着的（别人起的）不动。

用法
----
    python 程序/tools/launch_all.py                 # 全起（推荐：双击 DualGuard.exe 等价）
    python 程序/tools/launch_all.py --manual         # 只打印三条命令 + 代码地址
    python 程序/tools/launch_all.py --only server    # 只起服务端
    python 程序/tools/launch_all.py --check          # 只体检，不起任何进程
    python 程序/tools/launch_all.py --keep           # 壳关掉后不杀后台服务

演示时"把端口删掉"的做法：本文件里 SERVER_PORT / UPSTREAM_PORT 只从 backend.bat 读，
演示脚本里想串讲"三进程各自起"，用 --manual 打出来照着敲即可；要彻底不自动拉，
把 main() 里 `start_upstream` / `start_server` 两段去掉，只留 `start_shell`。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import socket
import shutil
import subprocess
import time
import sys
import urllib.error
import urllib.request
from pathlib import Path

# 控制台编码兜底：cmd 双击是 936、PowerShell 管道是 UTF-8，
# 打印中文时不因为编码不匹配抛 UnicodeEncodeError 把启动打断。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")   # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        pass

HERE = Path(__file__).resolve().parent          # 程序/tools（源码）或 _MEIPASS/tools（打包）
if getattr(sys, "frozen", False):
    # 打包成 DualGuard.exe 后有两种摆法，都要能认：
    #  ① 包根：DualGuard\DualGuard.exe        → SRC = DualGuard\程序
    #  ② 旧摆法：程序\dist\DualGuard.exe → SRC = 程序
    _exe_dir = Path(sys.executable).resolve().parent
    _sibling = _exe_dir / "程序"
    if _sibling.is_dir():
        ROOT = _exe_dir
        SRC = _sibling
    elif _exe_dir.name.lower() == "dist":
        SRC = _exe_dir.parent
        ROOT = SRC.parent
    else:
        SRC = _exe_dir
        ROOT = _exe_dir.parent
else:
    SRC = HERE.parent                            # 程序/
    ROOT = SRC.parent                            # 项目根
LOGDIR = SRC / "out"

# `shared/` 在 `程序/` 下，而本脚本是以 `tools\launch_all.py` 被执行的
# （sys.path[0] = 程序\tools）⇒ 直接 `from shared.ascii_tmp import …` 会 ModuleNotFoundError，
# 启动时只剩一行 `[ascii-tmp] 无法加载 shared.ascii_tmp：No module named 'shared'`，
# ASCII 临时目录这条防线静默失效（YuNet 就会在中文用户名下"一直没脸"）。
# 打包后 SRC 是包内 `程序\`，源码树里就是 `程序\`，两种摆法都在这里补一次。
for _p in (str(SRC), str(ROOT)):
    if _p and _p not in sys.path:
        sys.path.append(_p)

LAUNCH_LOCK = LOGDIR / "launcher.lock"


def _proc_created(pid: int) -> float:
    """进程创建时间（epoch 秒）；拿不到返回 0.0。用来识破 pid 复用。"""
    try:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, int(pid))      # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return 0.0
        try:
            created, exited = wintypes.FILETIME(), wintypes.FILETIME()
            kernel, user = wintypes.FILETIME(), wintypes.FILETIME()
            if not k32.GetProcessTimes(h, ctypes.byref(created), ctypes.byref(exited),
                                       ctypes.byref(kernel), ctypes.byref(user)):
                return 0.0
            ticks = (created.dwHighDateTime << 32) | created.dwLowDateTime
            return ticks / 1e7 - 11644473600.0
        finally:
            k32.CloseHandle(h)
    except Exception:  # noqa: BLE001
        return 0.0


def _lock_holder() -> int:
    """启动锁的持有者 pid（还活着才算）；没有/已死/pid 被复用都返回 0。"""
    try:
        raw = LAUNCH_LOCK.read_text(encoding="utf-8", errors="replace").split()
        pid = int(raw[0])
        created = float(raw[1]) if len(raw) > 1 else 0.0
    except Exception:  # noqa: BLE001
        return 0
    if pid <= 0 or pid == os.getpid():
        return 0
    cur = _proc_created(pid)
    if cur <= 0.0:
        return 0
    if created > 0.0 and abs(cur - created) > 3.0:
        return 0          # 同一个 pid 现在是别的进程了
    return pid


def _drop_lock() -> None:
    try:
        raw = LAUNCH_LOCK.read_text(encoding="utf-8", errors="replace").split()
        if raw and int(raw[0]) == os.getpid():
            LAUNCH_LOCK.unlink(missing_ok=True)
    except Exception:  # noqa: BLE001
        pass


def _take_lock() -> None:
    try:
        import atexit

        LOGDIR.mkdir(parents=True, exist_ok=True)
        LAUNCH_LOCK.write_text(f"{os.getpid()} {_proc_created(os.getpid()):.0f}\n",
                               encoding="utf-8")
        atexit.register(_drop_lock)
    except Exception:  # noqa: BLE001
        pass


# 判"已经在跑"只认这两个端口：上游 + 服务端。采集口 :8770 是可选件
# （用户没点"开始采集"时它不 LISTEN），拿它当必要条件会让第二个启动器起全套、
# 把正在跑的那一路顶掉（12-12 实测，老 8000/20091 被杀、端口换主）。
RUNNING_PORTS = (("PORT_FACE", 20091), ("PORT_OURS", 8000))


def shell_running() -> bool:
    """是不是已经有一个监控台壳（electron 跑在 ui-shell 界面下）在。"""
    try:
        # 注意：-Command 里不能出现成对的双引号 —— 经 subprocess 传参时会被剥掉，
        # Get-CimInstance 收到的是 `-Filter Name='electron.exe'`，报「无效查询」，
        # 函数于是永远返回 False（12-12 现场）。用 Where-Object 且只用单引号。
        ps = ("Get-CimInstance Win32_Process | Where-Object Name -eq 'electron.exe' "
              "| ForEach-Object { $_.CommandLine }")
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True, text=True, timeout=8,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout or ""
        return "ui-shell" in out.lower()
    except Exception:  # noqa: BLE001
        return False


def partial_stack_warning(c: dict) -> str:
    """半死状态下给一句人话；完整（两个都在听）或服务端都没起时返回空串。

    这种情况下面会起全套并停掉残留服务端，所以要先说明白，别让用户以为
    "只是把窗口提到前台"。
    """
    ours = int(c.get("PORT_OURS") or 8000)
    foe = int(c.get("PORT_FACE") or 20091)
    if port_listening(ours) and not port_listening(foe):
        return (f"[warn] :{ours} 已被占用但不完整（上游 :{foe} 没在听）。"
                f"下面会接管：残留的服务端会被停掉再重新起。")
    return ""


BACKEND_BAT = SRC / "configs" / "backend.bat"
LOCAL_BAT = SRC / "configs" / "backend.local.bat"   # install_env.py --bootstrap 生成
SECRETS_BAT = SRC / "secrets.bat"

# 三个被编排的进程（代码地址写在这里，方便别人对着看）
SERVICES = {
    "upstream": {
        "label": "上游鉴真（GenD 视觉 + tropa 音频）",
        "code": r"鉴真模型\RealHuman-Detection-Suite-v2.1\RealHuman-Detection-Suite\rh-ai-detector\app.py",
        "launched_by": r"程序\start_all.bat（第 93/98 行）或本脚本 start_upstream()",
    },
    "server": {
        "label": "后端 API（FastAPI / uvicorn）",
        "code": r"程序\server\api\main.py",
        "launched_by": r"程序\start_all.bat（第 106 行）或 dist\ShenYingServer\ShenYingServer.exe",
    },
    "shell": {
        "label": "桌面壳（Electron，本地 file:// 加载 web/index.html，接口打 8000）",
        "code": r"界面\ui-shell\main.js",
        "launched_by": r"本脚本 start_shell()（electron.exe . ；--no-shell 可关）",
    },
    "client": {
        "label": "采集客户端（PySide6：选窗口抓帧 + 人脸 ROI + 上行）",
        "code": r"程序\tools\capture_host.py",
        "launched_by": r"本脚本 start_capture_host()（无界面，网页当遥控器）",
    },
    "pet": {
        "label": "桌宠监听（会议门控 + 回环采集 + ASR + 诈骗规则 + 鉴真）",
        "code": r"程序\tools\mic_cue.py",
        "launched_by": r"本脚本 start_pet()（--no-pet 可关）",
    },
    "ball": {
        "label": "悬浮球宿主（轮询 /api/pet/state 改颜色）",
        "code": r"程序\tools\ball_state_host.py",
        "launched_by": r"本脚本 start_ball()（--no-ball 可关）",
    },
}

SET_RE = re.compile(r'^\s*set\s+"?([A-Za-z_][A-Za-z0-9_]*)=([^"]*)"?\s*$')



_NO_WINDOW_FLAGS = 0x08000000 if os.name == "nt" else 0


def _run(cmd, **kw):
    """跑控制台程序（powershell / tasklist / netstat）时不弹黑窗口。"""
    if os.name == "nt":
        kw.setdefault("creationflags", _NO_WINDOW_FLAGS)
    return subprocess.run(cmd, **kw)

def read_bat_vars(path: Path) -> dict:
    """把 set "K=V" 读成字典；模板里的 %VAR% 做一次展开。"""
    out: dict = {}
    if not path.exists():
        return out
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "gbk", "utf-8"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        return out
    for line in text.splitlines():
        m = SET_RE.match(line)
        if not m:
            continue
        k, v = m.group(1), m.group(2)
        for _ in range(3):  # 简单展开 %X%
            def sub(mm):
                return out.get(mm.group(1), mm.group(0))
            new = re.sub(r"%([A-Za-z_][A-Za-z0-9_]*)%", sub, v)
            if new == v:
                break
            v = new
        # 支持相对写法：backend.local.bat 里用 %~dp0..\..\运行环境\python311\python.exe
        # 指向随包交付的解释器，换机器/换目录都不用改文件。
        if "%~dp0" in v:
            v = v.replace("%~dp0", str(path.parent) + os.sep)
            v = os.path.normpath(v)   # 日志里别出现 configs\\..\\..\\
        out[k] = v
    return out


def bundled_python() -> "Path | None":
    """随包交付的解释器：<包根>\\运行环境\\python311\\python.exe。

    产品包里没有这条目录以外的依赖，也没有 conda，所以它一旦存在就用它。
    源码树里没有 运行环境\\，返回 None，仍按 backend.local.bat 走。
    """
    for base in (ROOT, SRC.parent, SRC):
        exe = base / "运行环境" / "python311" / "python.exe"
        if exe.is_file():
            return exe
    return None


def ensure_ascii_tmp() -> "Path | None":
    """挑一个 ASCII 且可写的临时目录，传给所有子进程（OpenCV 读 ONNX 只认窄字符路径）。

    为什么要启动器来做：`%TEMP%` 可能带中文用户名、也可能不可写（`tempfile` 会静默退回
    cwd，而产品目录也是中文）。这两种情况下 YuNet 会"静默降级成 none"，界面上只是
    "一直没脸"。这里先验一遍，挑不到就打 WARN（体检里也会显示），不再无声无息。
    """
    try:
        from shared.ascii_tmp import ascii_tmpdir, write_hint     # noqa: PLC0415
    except Exception as e:                                        # noqa: BLE001
        print(f"[ascii-tmp] 无法加载 shared.ascii_tmp：{e}", flush=True)
        return None
    d = ascii_tmpdir()
    if d is None:
        print("[ascii-tmp] [WARN] 没有可用的 ASCII 临时目录：中文用户名 + 不可写 TEMP 会让"
              " YuNet 静默降级成 none（界面表现是「一直没脸」）", flush=True)
        return None
    os.environ["DUALGUARD_ASCII_TMP"] = str(d)
    write_hint(d)
    print(f"[ascii-tmp] 临时目录：{d}", flush=True)
    return d


def cfg() -> dict:
    """合并 backend.bat + backend.local.bat + secrets.bat + 环境变量（后者优先）。

    backend.bat 只写 SUITE 和三个端口；backend.local.bat 由
    `install_env.py --bootstrap` 生成（本机解释器路径，用 conda 还是 venv 各不相同），
    不入 git。都没有时才退回"用 %USERPROFILE% 推 conda 环境"的老默认值。
    """
    v = read_bat_vars(BACKEND_BAT)
    v.update(read_bat_vars(LOCAL_BAT))
    v.update(read_bat_vars(SECRETS_BAT))

    # 随包解释器优先级最高（产品包里 运行环境\python311 一定跟包走）：
    # backend.local.bat 是**本机**路径，从开发机同步过去就会指到别人的 conda，
    # 换机器必错。这里显式压过它；环境变量（下面那轮）仍然最强，方便临时覆盖。
    bundled = bundled_python()
    if bundled:
        v["PY_SY"] = str(bundled)
        v["PY_RHAI"] = str(bundled)

    home = Path(os.environ.get("USERPROFILE") or Path.home())
    defaults = {
        "PORT_OURS": "8000",
        "PORT_FACE": "20091",
        "SINGLE_UPSTREAM": "1",
        "PY_RHAI": str(home / ".conda" / "envs" / "rhai" / "python.exe"),
        "PY_SY": str(home / ".conda" / "envs" / "shenying" / "python.exe"),
    }
    for k, d in defaults.items():
        if not v.get(k):
            v[k] = d
    for k in ("SUITE", "PY_RHAI", "PY_SY", "PORT_FACE", "PORT_OURS", "PORT_LIVE",
              "SHENYING_RECHECK_KEY", "SHENYING_AUDIO_RECHECK_KEY", "SHENYING_TOKEN",
              "SINGLE_UPSTREAM"):
        if os.environ.get(k):
            v[k] = os.environ[k]

    # 产品包自带上游套件：backend.bat 里的 SUITE 是开发机的 junction（C:\rh-suite2），
    # 换台机器根本没有这个路径，也不一定能往 C:\ 根目录建链接。这里先就地兜底：
    # SUITE 走不通、而包里 鉴真模型\... 有 app.py，就直接指过去（不再依赖 junction）。
    suite_now = v.get("SUITE") or ""
    if suite_now:
        try:
            suite_ok = (Path(suite_now) / "rh-ai-detector" / "app.py").is_file()
        except OSError:
            suite_ok = False
        if not suite_ok:
            tgt = _suite_target()
            if (tgt / "rh-ai-detector" / "app.py").is_file():
                print(f"[suite] backend.bat 的 SUITE 走不通（{suite_now}）→ 直接用包内的 {tgt}")
                v["SUITE"] = str(tgt)
    if bundled:
        # 产品包一律用包里那份套件：开发机的 C:\rh-suite2 指向源码树，
        # 让交付包借道它 == 队友拿到的是"我这台机器的代码"，不是包里那份。
        tgt = _suite_target()
        if (tgt / "rh-ai-detector" / "app.py").is_file():
            if os.path.normcase(str(tgt)) != os.path.normcase(str(suite_now or "")):
                print(f"[suite] 产品包模式：SUITE 用包内那份 {tgt}")
            v["SUITE"] = str(tgt)
    return v


def port_listening(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.6)
        return s.connect_ex((host, port)) == 0


def wait_port(port: int, timeout: float, what: str) -> bool:
    t0 = time.time()
    while time.time() - t0 < timeout:
        if port_listening(port):
            return True
        time.sleep(0.5)
    print(f"[timeout] {what} :{port} 在 {timeout:.0f}s 内没有 LISTEN")
    return False


def http_ok(url: str, headers: dict | None = None, timeout: float = 4.0) -> tuple[bool, str]:
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read(400)
            return True, f"{r.status} {body[:200]!r}"
    except urllib.error.HTTPError as e:
        return False, f"HTTP {e.code}"
    except Exception as e:  # noqa: BLE001
        return False, f"{type(e).__name__}: {e}"


def healthz_axes(url: str, timeout: float = 4.0) -> dict:
    """读 /healthz 的三条轴状态。拿不到就返回空字典（调用方按"不知道"处理）。"""
    try:
        with urllib.request.urlopen(urllib.request.Request(url), timeout=timeout) as r:
            d = json.loads(r.read().decode("utf-8", "replace"))
    except Exception:  # noqa: BLE001
        return {}
    return {
        "recheck": str(d.get("recheck_backend") or ""),
        "audio": str(d.get("audio_recheck_backend") or ""),
        "gen": d.get("generated_available"),
    }


def spawn(name: str, cmd: list, cwd: Path, env_extra: dict) -> subprocess.Popen:
    LOGDIR.mkdir(parents=True, exist_ok=True)
    log = open(LOGDIR / f"launcher_{name}.log", "ab", buffering=0)
    env = os.environ.copy()
    env.update({k: str(v) for k, v in env_extra.items() if v is not None})
    # 明确关掉"把自己当 node"的继承变量，避免 Electron 被当 Node 起（历史坑）
    env.pop("ELECTRON_RUN_AS_NODE", None)
    print(f"[start] {name}: {Path(cmd[0]).name} (cwd={cwd})")
    flags = 0
    if os.name == "nt":
        # DETACHED_PROCESS：子进程不挂在启动器的控制台上。
        # 2026-12-09 实测：只给 CREATE_NO_WINDOW 时子进程仍共用父控制台，
        # 启动器一退出（关控制台窗口 / Ctrl+C / 脚本跑完），ShenYingServer 被
        # 一起带走 —— 端口 8000 消失、20091 还活着，界面变成"永远等待结果"。
        flags = (subprocess.CREATE_NEW_PROCESS_GROUP
                 | getattr(subprocess, "CREATE_NO_WINDOW", 0)
                 | getattr(subprocess, "DETACHED_PROCESS", 0))
    return subprocess.Popen(cmd, cwd=str(cwd), env=env, stdout=log, stderr=subprocess.STDOUT, creationflags=flags)


def pid_alive(pid: int) -> bool:
    """PID 还活着吗（Windows 用 OpenProcess，不用 os.kill：后者在 Windows 上会 TerminateProcess）。"""
    if not pid or pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except Exception:  # noqa: BLE001
            return False
    import ctypes

    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    try:
        code = ctypes.c_ulong(0)
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return code.value == 259  # STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def pid_path(name: str) -> Path:
    return LOGDIR / f"{name}.pid"


def running_pid(name: str) -> int:
    """读 pid 文件；死了就清掉。返回 0 表示没有活着的实例。"""
    p = pid_path(name)
    try:
        pid = int(p.read_text(encoding="utf-8").strip() or 0)
    except Exception:  # noqa: BLE001
        return 0
    if pid_alive(pid):
        return pid
    p.unlink(missing_ok=True)
    return 0


def remember_pid(name: str, proc: subprocess.Popen | None) -> None:
    if proc is not None:
        try:
            pid_path(name).write_text(str(proc.pid), encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass


def http_json(url: str, timeout: float = 6.0) -> dict | None:
    """直接取 JSON（不用 http_ok 的可读串：里面 bytes repr 的 \\xNN 会让 json 解析失败）。"""
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", errors="replace"))
    except Exception:  # noqa: BLE001
        return None


def stale_hint(url: str, name: str) -> None:
    """端口已在跑时提醒一句：跳过的是"起"，不是"版本对"。

    今晚的坑：8000 上跑的是改代码之前的旧进程，接口全 401，代码却是新的。
    用 /healthz 的 uptime_s 反推启动时刻，让人一眼看出"它比我的提交老"。
    """
    data = http_json(url)
    if not data:
        ok, msg = http_ok(url, timeout=6.0)
        print(f"         └ {name} 未通过健康检查：{msg}")
        return
    try:
        up = float(data.get("uptime_s") or 0)
    except Exception:  # noqa: BLE001
        up = 0.0
    if up <= 0:
        print(f"         └ 若刚改过代码，先停掉再起：跳过不等于版本对")
        return
    started = time.strftime("%H:%M:%S", time.localtime(time.time() - up))
    print(f"         └ 它起于 {started}（已跑 {up/60:.0f} 分钟）；"
          f"若最后一次提交晚于这个时间，先停掉再起 —— 跳过不等于版本对")


SUITE_REL = ("鉴真模型", "RealHuman-Detection-Suite-v2.1", "RealHuman-Detection-Suite")


def _suite_target() -> Path:
    """仓库里上游套件的真实位置（目录挪过也能找到）。"""
    cand = ROOT.joinpath(*SUITE_REL)
    if (cand / "rh-ai-detector" / "app.py").is_file():
        return cand
    base = ROOT / "鉴真模型"
    if base.is_dir():
        for p in base.glob("*/*/rh-ai-detector/app.py"):
            return p.parent.parent
    return cand


def ensure_suite_link(link: str) -> str:
    """保证 backend.bat 里的 SUITE（默认 C:\\rh-suite2）能走到真实套件。

    2026-12-09 项目根目录改名后，这条 junction 变成死链：链接本身还在
    （`lexists` 为真），但一列目录就报「未能找到路径的一部分」，上游起不来，
    只留下一句「上游代码不存在」。链接是仓库外的绝对路径，git 管不到它，
    所以每次启动都对一遍、断了就重建 —— 别指望上一个人记得手工修。
    """
    if not link:
        return link
    exe = Path(link) / "rh-ai-detector" / "app.py"
    if exe.is_file():
        return link
    target = _suite_target()
    if not (target / "rh-ai-detector" / "app.py").is_file():
        print(f"[FAIL] 上游套件找不到：{target}（仓库里没有，链接也没指向它）")
        return link
    lp = Path(link)
    if lp.is_dir() and not os.path.islink(lp):
        print(f"[FAIL] {link} 是个真目录、不是链接，不敢动；请手工处理")
        return link
    print(f"[link] {link} 走不通 → 重建链接到 {target}")
    _run(["powershell", "-NoProfile", "-Command",
                    f"if (Test-Path -LiteralPath '{link}') {{ "
                    f"Remove-Item -LiteralPath '{link}' -Force -Recurse }}"],
                   capture_output=True)
    r = _run(["powershell", "-NoProfile", "-Command",
                        f"New-Item -ItemType Junction -Path '{link}' -Target '{target}' | Out-Null"],
                       capture_output=True, text=True, errors="replace")
    if not (Path(link) / "rh-ai-detector" / "app.py").is_file():
        print(f"[FAIL] 重建链接失败：{(r.stderr or r.stdout or '').strip()[:200]}")
    else:
        print(f"[link] 好了：{link} -> {target}")
    return link


def start_upstream(c: dict, wait: float) -> subprocess.Popen | None:
    port = int(c.get("PORT_FACE") or 20091)
    if port_listening(port):
        print(f"[skip] 上游已在 :{port} LISTEN（不是我起的，退出时不动它）")
        stale_hint(f"http://127.0.0.1:{port}/api/health", "上游")
        return None
    py = c.get("PY_RHAI") or ""
    suite = ensure_suite_link(c.get("SUITE") or "")
    if not py or not Path(py).exists():
        print(f"[FAIL] 上游解释器不存在：{py or '(backend.bat 里没有 PY_RHAI)'}")
        return None
    svc = Path(suite) / "rh-ai-detector"
    if not (svc / "app.py").exists():
        print(f"[FAIL] 上游代码不存在：{svc / 'app.py'}（backend.bat 的 SUITE 指向 {suite}）")
        return None
    env = {
        "PYTHONPATH": str(SRC / "_windows_shim"),
        # 用户机器上 %APPDATA%\Python\Py311\site-packages 里的旧 fastapi/starlette/cv2
        # 会遮蔽随包那份（第五轮实测 8 条测试红、Router(on_startup) TypeError）。
        "PYTHONNOUSERSITE": "1",
        "RHAI_API_KEY": c.get("SHENYING_RECHECK_KEY") or "",
        "RHAI_PORT": port,
        "RHAI_INTRA_THREADS": "6",
    }
    p = spawn("upstream", [py, "app.py"], svc, env)
    wait_port(port, wait, "上游")
    return p


def ensure_server_configs(exe_dir: Path) -> None:
    """把 configs/server.yaml 与 secrets.bat 放到服务端 exe 同级。

    打包后的服务端 `ROOT = exe 所在目录`，它去 `ROOT/configs/server.yaml` 读配置、
    去 `ROOT/secrets.bat` 补上游 key（`server/api/main.py:50-59`）。
    PyInstaller 不会自动带这两个文件，缺了的后果不是报错而是**静默走内置默认值**：
    2026-12-09 冷启动实测就是这么翻车的——复核被当成 `enabled=false` 关掉，
    融合退回 enter_p=0.8/exit_p=0.55、audio_ai_threshold=0.98，
    界面上一切正常，只是鉴真整条链没在工作。

    只在缺失或源码更新时覆盖，别人的改动不硬盖。
    """
    import shutil

    cfg_dst = exe_dir / "configs" / "server.yaml"
    cfg_src = SRC / "configs" / "server.yaml"
    copied = []
    if cfg_src.exists():
        need = (not cfg_dst.exists()) or (cfg_src.stat().st_mtime > cfg_dst.stat().st_mtime)
        if need:
            cfg_dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(cfg_src, cfg_dst)
            copied.append("configs/server.yaml")
    sec_src = SRC / "secrets.bat"
    sec_dst = exe_dir / "secrets.bat"
    if sec_src.exists() and not sec_dst.exists():
        shutil.copy2(sec_src, sec_dst)
        copied.append("secrets.bat")
    if copied:
        print(f"[cfg] 已补到 {exe_dir}：{', '.join(copied)}")
    elif not cfg_dst.exists():
        print(f"[WARN] 找不到 {cfg_src}，服务端会用内置默认值（复核可能被判为未启用）")


def start_server(c: dict, wait: float) -> subprocess.Popen | None:
    port = int(c.get("PORT_OURS") or 8000)
    if port_listening(port):
        print(f"[skip] 服务端已在 :{port} LISTEN（不是我起的，退出时不动它）")
        stale_hint(f"http://127.0.0.1:{port}/healthz", "服务端")
        return None
    up = c.get("PORT_FACE") or "20091"
    env = {
        "SHENYING_TOKEN": c.get("SHENYING_TOKEN") or "dev-token",
        "SHENYING_FACE_BACKEND": "recheck",
        # 这两行是 2026-12-09 冷启动实测补的：只给 URL 不够，
        # `server/api/main.py:100/125` 的开关是 SHENYING_RECHECK / SHENYING_AUDIO_RECHECK，
        # 不设就走 yaml；而打包版没带 yaml 时它们默认关，日志会写"未启用"，界面却一切正常。
        "SHENYING_RECHECK": "1",
        "SHENYING_AUDIO_RECHECK": "1",
        "SHENYING_RECHECK_URL": f"http://127.0.0.1:{up}",
        "SHENYING_RECHECK_KEY": c.get("SHENYING_RECHECK_KEY") or "",
        "SHENYING_AUDIO_RECHECK_URL": f"http://127.0.0.1:{up}",
        "SHENYING_AUDIO_RECHECK_KEY": c.get("SHENYING_AUDIO_RECHECK_KEY") or c.get("SHENYING_RECHECK_KEY") or "",
        # 2026-12-09：整脸生成轴的模型默认按"仓库里的历史位置"找
        # （`模型资源\gend_feat.onnx`），那份已经在 12-03 挪进 `models\face\`。
        # 打包版 ROOT 是 exe 目录，相对路径根本找不到 → /healthz 报
        # `generated_available:false / 缺特征模型`。这里按 `generated_scorer._resolve()`
        # 的契约直接给根目录（它会拼 `face\<name>`）。
        "SHENYING_MODELS": str(SRC / "models"),
    }
    exe = SRC / "dist" / "ShenYingServer" / "ShenYingServer.exe"
    if exe.exists():
        ensure_server_configs(exe.parent)
        p = spawn("server", [str(exe)], exe.parent, env)

    else:
        py = c.get("PY_SY") or sys.executable
        print(f"[warn] 没有 {exe}，退回源码模式：{py} -m uvicorn ...")
        p = spawn("server", [py, "-m", "uvicorn", "server.api.main:app",
                             "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
                  SRC, env)
    wait_port(port, wait, "服务端")
    return p


# 壳是不是"还没让用户看见就退了"（单实例让位 / 启动失败）。
# 2026-12-11 第三、四轮：这种情况下 finally 把刚起的服务全 terminate，
# 用户看到的是"双击了一下，什么都没发生"。
SHELL_QUICK_EXIT = False
SHELL_QUICK_EXIT_S = 6.0


def _proc_image(pid: int) -> str:
    """pid 的可执行文件路径（取不到返回空串）。"""
    try:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, int(pid))       # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ""
        try:
            n = wintypes.DWORD(1024)
            buf = ctypes.create_unicode_buffer(1024)
            if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
                return buf.value or ""
            return ""
        finally:
            k32.CloseHandle(h)
    except Exception:  # noqa: BLE001
        return ""


def _existing_shell_pid() -> int | None:
    """已经有一个 DualGuard 窗口时返回它的 pid。

    壳用 `requestSingleInstanceLock()`（`界面/ui-shell/main.js:20`），第二个实例会立刻退出。
    与其起一个必死的壳、再被当成"用户关窗"，不如先看有没有现成的。
    """
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        found: list[int] = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
        def _cb(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            n = user32.GetWindowTextLengthW(hwnd)
            if n <= 0:
                return True
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            title = (buf.value or "").strip()
            if not (title == "DualGuard" or title.startswith("DualGuard ")):
                return True
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if not pid.value:
                return True
            # 只看 electron：02-一键启动.bat 里 `title DualGuard` 会让 cmd/终端窗口也叫这个名，
            # 早先按标题判会把启动器自己的控制台当成"已有壳"（12-11 第四轮现场踩到）。
            if not _proc_image(int(pid.value)).lower().endswith("electron.exe"):
                return True
            found.append(int(pid.value))
            return False        # 找到第一个就停；多余的那个 return 2026-12-11 已删（不可达）

        user32.EnumWindows(_cb, 0)
        return found[0] if found else None
    except Exception:  # noqa: BLE001
        return None


def start_shell(c: dict, base: str, hold: bool) -> subprocess.Popen | None:
    """桌面壳：Electron 打开本地 web/index.html，接口地址经 SHENYING_API 传给页面。

    方案 A（5号 8bb833a）：壳 loadFile 本地 `ui-shell/web/index.html`，
    `main.js:8` 读 `SHENYING_API` → `?api=` → `route-settings.js` 落成页面配置。
    **不能给 `SHENYING_URL`** —— 那是"回退到从 HTTP 取页面"的开关，而 1号 0ab7a12
    之后 8000 不再托管页面（/index.html 404），设了只会开出 404 页。
    """
    shell_dir = ROOT / "界面" / "ui-shell"
    electron = shell_dir / "node_modules" / "electron" / "dist" / "electron.exe"
    if not electron.exists():
        print(f"[FAIL] Electron 不在：{electron}（先在 ui-shell 里 npm install）")
        return None
    existing = _existing_shell_pid()
    if existing:
        # 已经有一个壳在跑：照常起一次 electron，第一个实例收到 second-instance 后会把
        # 窗口提到前台并弹通知，第二个自己秒退（12-11 第四、五轮）。
        # 秒退会被 _note_quick_exit 认成"没让用户看见"，所以服务不会跟着收尾。
        print(f"[tip] 客户端已经在运行（pid={existing}），这次只把它的窗口提到前台")

    env = {"SHENYING_API": base.rstrip("/")}
    t0 = time.time()
    p = spawn("shell", [str(electron), "."], shell_dir, env)
    if hold:
        print("[hold] 等壳退出（关掉窗口即收尾；Ctrl+C 也可以）")
        try:
            p.wait()
        except KeyboardInterrupt:
            pass
        _note_quick_exit(time.time() - t0)
    return p


def _note_quick_exit(lived: float) -> None:
    """壳活得太短 = 没让用户看见就退了：不当成"关窗"，服务不收尾。"""
    global SHELL_QUICK_EXIT
    if lived < SHELL_QUICK_EXIT_S:
        SHELL_QUICK_EXIT = True
        print(f"[note] 客户端只存活 {lived:.1f}s 就退出了（多半是已有实例占着单实例锁）。")
        print("[note] 后台服务保持运行，不会跟着退出；要看窗口点 06-启动监控台.bat。")


def cmdline_of(pid: int) -> str:
    """取某个进程的完整命令行（查不到返回空串）。"""
    ps = ("Get-CimInstance Win32_Process -Filter \"ProcessId={0}\" | "
          "Select-Object -ExpandProperty CommandLine").format(int(pid))
    r = _run(["powershell", "-NoProfile", "-Command", ps], capture_output=True,
             text=True, timeout=25, encoding="utf-8", errors="replace")
    return (r.stdout or "").strip()


def start_guarded(name: str, label: str, fn, c: dict, base: str) -> subprocess.Popen | None:
    """没有端口的子进程（采集口/桌宠/球）用 pid 文件去重。

    2026-12-09 实测：这三个不占独占端口时会被起第二份 —— 两个 capture_host 同时
    绑 8770（allow_reuse_address，请求随机落到其中一个），两份 mic_cue 抢同一个回环，
    两份悬浮球叠在一起。端口查不出重复，所以只能记账。
    """
    pid = running_pid(name)
    if pid:
        if name == "pet":
            want = bool(os.environ.get("SHENYING_PET_NO_GATE"))
            cmd = cmdline_of(pid)
            has = "--no-meeting-gate" in cmd
            # 取不到命令行（cmd 为空）也当「不一致」：权限受限时宁可多起一次，
            # 也不能把带门控的旧进程当成这次要的。委托方（1号）提的 P3 边界。
            if not cmd or has != want:
                print(f"[fix] {label}pid={pid} 的门控参数和这次不一致"
                      f"（{'带' if has else '不带'} --no-meeting-gate），先停掉再起")
                try:
                    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                                   capture_output=True, timeout=20)
                except Exception:  # noqa: BLE001
                    pass
                time.sleep(1.5)
            else:
                print(f"[skip] {label}已在跑 pid={pid}（门控参数一致；要换新的先关掉）")
                return None
        else:
            print(f"[skip] {label}已在跑 pid={pid}（上一轮留下的；要换新的先把它关掉）")
            return None
    proc = fn(c, base)
    remember_pid(name, proc)
    return proc


def start_capture_host(c: dict, base: str) -> subprocess.Popen | None:
    """采集端的本地控制口（不弹窗）：网页当遥控器用。

    为什么要它：采集要靠 WGC + WASAPI，必须跑成本机进程；但演示只允许有一个交互窗口，
    所以采集进程不带界面，网页通过 http://127.0.0.1:8770 列窗口 / 开始 / 停止。
    """
    py = c.get("PY_SY") or sys.executable
    env = {"PYTHONPATH": str(SRC), "PY_SY": py, "PYTHONNOUSERSITE": "1",
           "SHENYING_CAPTURE_PORT": os.environ.get("SHENYING_CAPTURE_PORT", "8770")}
    p = spawn("capture_host", [py, "-m", "tools.capture_host"], SRC, env)
    time.sleep(1.2)
    if p.poll() is not None:
        print(f"[WARN] 采集控制口一起来就退了，看 {LOGDIR}\\launcher_capture_host.log")
        return p
    port = env["SHENYING_CAPTURE_PORT"]
    print(f"[ok] 采集控制口 ::{port}（网页里选窗口开始采集；不带界面窗口）")
    return p


def start_pet(c: dict, base: str) -> subprocess.Popen | None:
    """桌宠监听：会议门控 → 回环/麦克风 → SenseVoice → 规则 → 命中才喂鉴真。

    `--recheck` 必须带：不带就只有"听 + 转写 + 打关键词"，不接鉴真模型
    （mic_cue.py:432 默认是关的，2026-12-09 之前一键启动因此少了这一环）。
    `--i-consent` 让自动化跳过授权弹窗；授权文案本身仍由 client/consent.py 管。
    `--quiet` 让探针窗隐藏、只留托盘（1号 41674ba）：演示时桌面上不该多一个窗口，
    状态看悬浮球就够；要排查就单独 `python tools\\mic_cue.py` 起带窗的。
    """
    script = SRC / "tools" / "mic_cue.py"
    if not script.exists():
        print(f"[FAIL] 桌宠监听脚本不存在：{script}")
        return None
    # 2026-12-11（2号 拍板）：产品默认 **loopback**。
    # auto 会在回环静音 6 秒后自己切到麦克风 —— 演示幕 5A 是"外放合成音"，
    # 一换源就把那段告警顶掉（1号 和我都撞过）。要真麦克风就显式
    # `--source mic`，或用环境变量 SHENYING_PET_SOURCE 覆盖。
    pet_source = (os.environ.get("SHENYING_PET_SOURCE") or "loopback").strip() or "loopback"
    # 12-11 3号 实测：只给 --source loopback 不够 —— 门控还开着时
    # 不在腾讯会议里就一条 [audio] 轮次都不产生，幕 5A 会「话都说完了球还不红」。
    # 演示要传 --pet-no-gate（或环境变量 SHENYING_PET_NO_GATE=1）。
    no_gate = bool(os.environ.get("SHENYING_PET_NO_GATE"))
    cmd = [
        c.get("PY_SY") or "python", str(script),
        "--recheck",
        "--source", pet_source,
        "--publish", base.rstrip("/"),
        "--i-consent",
        "--quiet",
    ]
    if no_gate:
        cmd.append("--no-meeting-gate")
    pet_env = {"SHENYING_TOKEN": c.get("SHENYING_TOKEN")}
    if no_gate:
        # 12-13 A 路径：门控关了=一直在听，改用单句直判（SHENYING_PET_AUDIO_DIRECT=1）。
        # 否则走周期聚合，首警拖到十几秒、且 4.04s 切窗把证据稀释（3号 实测 0.9987→0.54/0.79）。
        pet_env["SHENYING_PET_AUDIO_DIRECT"] = "1"
    p = spawn("pet", cmd, SRC, pet_env)
    time.sleep(1.5)                   # 让 ASR 加载失败的报错先落进日志
    if p.poll() is not None:
        print(f"[WARN] 桌宠监听起来就退了，看 {LOGDIR}\\launcher_pet.log")
    else:
        print("[ok] 桌宠监听已起（会议里才识别；不在会议里不转写）")
    return p


def ball_host_pids() -> list[int]:
    """按命令行找在跑的球宿主（python.exe / pythonw.exe 都算）。"""
    try:
        ps = ("Get-CimInstance Win32_Process -Filter \"Name='python.exe' or Name='pythonw.exe'\" | "
              "Where-Object { $_.CommandLine -like '*ball_state_host*' } | "
              "Select-Object -ExpandProperty ProcessId")
        r = _run(["powershell", "-NoProfile", "-Command", ps],
                           capture_output=True, text=True, timeout=25,
                           encoding="utf-8", errors="replace")
        return [int(x.strip()) for x in (r.stdout or "").splitlines() if x.strip().isdigit()]
    except Exception:  # noqa: BLE001
        return []


def ball_scale_from_settings(base: str, token: str, default: str = "0.875") -> str:
    """读后端设置里的 ball_scale。

    以前这里硬写 0.875：用户在设置页把球径改成 48 或 64 之后，每次启动都会被
    球宿主判成"命令行与设置不一致"→ 换进程重启一次（日志里那行"换进程重启"）。
    多花 2~3 秒，还让 [ok] 那行看起来像失败。读设置就没这问题。
    """
    import json as _json
    import urllib.request
    url = base.rstrip("/") + "/api/pet/settings"
    try:
        req = urllib.request.Request(url)
        if token:
            req.add_header("Authorization", "Bearer " + token)
        with urllib.request.urlopen(req, timeout=3.0) as r:
            obj = _json.loads(r.read().decode("utf-8"))
        v = str((obj or {}).get("ball_scale") or "").strip()
        if v in ("0.75", "0.875", "1.0"):
            return v
    except Exception:  # noqa: BLE001 - 读不到就用默认档，不要卡住启动
        pass
    return default



def pythonw_of(py: str) -> str:
    """同一个解释器目录下的 pythonw.exe；找不到就原样返回。

    2026-12-10 实测：用 python.exe 起球、并把 stdout 重定向到日志文件时，
    球会打 `[ball][warn] 球窗口仍然没有画面`（分层窗口不能被隐藏控制台拉起），
    一键启动出来的球是白的；换成 pythonw.exe 就正常（像素 std≈40）。
    """
    raw = py or "python"
    p = Path(raw)
    cand = p.with_name("pythonw" + (p.suffix or ".exe")) if p.suffix else p.with_name("pythonw.exe")
    if cand.exists():
        return str(cand)
    # PY_SY 常常是裸命令名（只在 PATH 上），这时先解析出真路径再换
    hit = shutil.which(raw)
    if hit:
        hp = Path(hit)
        cand = hp.with_name("pythonw" + (hp.suffix or ".exe"))
        if cand.exists():
            return str(cand)
    return raw


def start_ball(c: dict, base: str) -> subprocess.Popen | None:
    """悬浮球宿主：轮询 `/api/pet/state`，按 status/level 换色。

    球本身是 `桌宠` 的产物（第三方交付），这里只跑宿主脚本。
    """
    script = SRC / "tools" / "ball_state_host.py"
    if not script.exists():
        print(f"[WARN] 球宿主不存在，跳过：{script}")
        return None
    cmd = [
        pythonw_of(str(c.get("PY_SY") or "python")), str(script),
        "--api", base.rstrip("/"),
        "--token", c.get("SHENYING_TOKEN") or "",
        "--scale", ball_scale_from_settings(base, c.get("SHENYING_TOKEN") or ""),
    ]
    p = spawn("ball", cmd, SRC, {})
    # 球宿主在"设置里的球径 ≠ 命令行 --scale"时会**换进程重启**（_restart_with_scale），
    # 父进程退出、子进程接管 —— 这时 poll() 非空并不代表球没起来，别拿它当失败报警。
    time.sleep(1.0)
    if p.poll() is not None:
        time.sleep(2.0)
        real = ball_host_pids()
        if real:
            print(f"[start] ball: 换进程重启（球径设置与命令行不同），新 pid={real[0]}")
            print(f"[ok] 悬浮球已起（pid {real[0]}）")
            return p
        print(f"[WARN] 球宿主起来就退了，看 {LOGDIR}\\launcher_ball.log")
    else:
        print("[ok] 悬浮球已起")
    return p


def manual(c: dict) -> None:
    up = c.get("PORT_FACE") or "20091"
    ours = c.get("PORT_OURS") or "8000"
    suite = c.get("SUITE") or r"C:\rh-suite2"
    print("=" * 78)
    print("三条启动命令（逐个敲，配 --manual 讲进程用）")
    print("=" * 78)
    print(f"""
[1] 上游鉴真 :{up}   代码 {SERVICES['upstream']['code']}
    cd "{suite}\\rh-ai-detector"
    set PYTHONPATH={SRC}\\_windows_shim
    set RHAI_API_KEY=%SHENYING_RECHECK_KEY%
    set RHAI_PORT={up}
    "{c.get('PY_RHAI')}" app.py

[2] 后端 API :{ours}   代码 {SERVICES['server']['code']}
    "{SRC}\\dist\\ShenYingServer\\ShenYingServer.exe"
    （源码模式：{c.get('PY_SY')} -m uvicorn server.api.main:app --host 127.0.0.1 --port {ours}）

[3] 桌面壳（Electron 控制台）  代码 {SERVICES['shell']['code']}
    cd "{ROOT}\\界面\\ui-shell"
    set SHENYING_API=http://127.0.0.1:{ours}
    node_modules\\electron\\dist\\electron.exe .
    （local file:// 加载 web/index.html；地址只当接口用，别设 SHENYING_URL）

[4] 采集（无窗口，网页当遥控器）  代码 {SERVICES['client']['code']}
    "{c.get('PY_SY')}" -m tools.capture_host
    （监听 127.0.0.1:8770；网页里选窗口 → 开始采集。演示只留一个交互窗口，所以默认不起界面）
    （无界面，网页里选窗口）

[5] 桌宠监听        代码 {SERVICES['pet']['code']}
    "{c.get('PY_SY')}" "{SRC}\\tools\\mic_cue.py" --recheck --source loopback --publish http://127.0.0.1:{ours} --i-consent --quiet
    （--recheck 不带就只打关键词、不接鉴真；--quiet 藏探针窗只留托盘）

[6] 悬浮球          代码 {SERVICES['ball']['code']}
    "{c.get('PY_SY')}" "{SRC}\\tools\\ball_state_host.py" --api http://127.0.0.1:{ours} --token <SHENYING_TOKEN> --scale 0.875
""")


# 名字里带这些字的播放设备，回环基本收不到对方声音：
# 虚拟声卡/串流设备自己不出声，回环里永远是静音，桌宠会一直判「不在会议」。
VIRTUAL_AUDIO_HINTS = (
    "steam streaming", "vb-audio", "voicemeeter", "virtual audio", "virtual cable",
    "cable output", "cable input", "虚拟", "loopback",
)


def default_playback_device() -> tuple[str, str]:
    """系统默认播放设备的名字（console 角色）。不发声、不改设置，只读。

    桌宠用系统回环抓对方声音，回环绑的就是这台设备（server/core/mic_vad.py::_pick_loopback）。
    读不到时返回 ("", 原因)。
    """
    try:
        from win_audio import default_playback_name
    except Exception as exc:  # noqa: BLE001
        return "", f"win_audio 不可用：{exc}"
    try:
        return default_playback_name("console"), ""
    except Exception as exc:  # noqa: BLE001
        return "", str(exc)


def default_comm_device() -> tuple[str, str]:
    """默认**通信**设备（腾讯会议 / QQ / 微信语音读的是这个角色）。"""
    try:
        from win_audio import default_playback_name
    except Exception as exc:  # noqa: BLE001
        return "", f"win_audio 不可用：{exc}"
    try:
        return default_playback_name("communications"), ""
    except Exception as exc:  # noqa: BLE001
        return "", str(exc)


def check_audio_source() -> bool:
    """体检默认播放设备。返回 False 表示这台设备上跑不出结果。"""
    name, err = default_playback_device()
    if not name:
        print(f"默认播放设备        : 读不到（{err}）")
        print("                     → 桌宠回环拿不到设备，会自动退回麦克风，只听得到本机说话")
        return False
    lowered = name.lower()
    hit = next((h for h in VIRTUAL_AUDIO_HINTS if h in lowered), "")
    if hit:
        print(f"默认播放设备        : {name}")
        print(f"                     → [WARN] 像虚拟/串流设备（命中 “{hit}”），回环里永远是静音，")
        print("                       桌宠会一直判「不在会议」。改成真实扬声器/耳机：")
        print('                       powershell 程序\\tools\\set_default_audio.ps1 -Name "<设备名片段>"')
        return False
    print(f"默认播放设备        : {name}  （桌宠回环抓的就是它）")

    comm, _ = default_comm_device()
    if comm and comm != name:
        # 这一条最容易踩：在「声音设置」里改默认设备，只改 console/multimedia，
        # 通信角色单独有一项。腾讯会议照旧往旧设备播，回环录的却是新设备 —— 录到一片静音。
        # 只报警不改 ok：这台机器上未必用会议软件（自测/演示也可能只抓窗口），
        # 让它把 --check 判死会让"体检"变成噪音；但演示前必须处理。
        print(f"默认通信设备        : {comm}")
        print("                     → [WARN] 和默认播放设备不是同一台。腾讯会议/QQ/微信语音走的是")
        print("                       「通信」角色，声音会进前者、回环录的是后者，桌宠听到的是静音。")
        print('                       一条命令把三个角色设成同一台：')
        print('                       powershell 程序\\tools\\set_default_audio.ps1 -Name "<设备名片段>"')
        return True
    if comm:
        print(f"默认通信设备        : {comm}  （与播放设备一致）")
    return True


def _text_of(msg, limit: int = 160) -> str:
    """http_ok() 拿回的是 '200 b\'{"ok":true...\''（状态码 + bytes repr），去掉壳再打印。"""
    try:
        s = bytes(msg).decode("utf-8", "replace") if isinstance(msg, (bytes, bytearray)) else str(msg)
        i = s.find("b'")
        j = s.find('b"')
        k = min([x for x in (i, j) if x >= 0], default=-1)
        if k >= 0:
            head, body = s[:k].strip(), s[k + 2:]
            if body[-1:] in ("'", '"'):
                body = body[:-1]
            s = (head + " " + body).strip()
        s = s.replace("\\'", "'").replace('\\"', '"')
        return s[:limit] + ("\u2026" if len(s) > limit else "")
    except Exception:                                        # noqa: BLE001
        return str(msg)[:limit]


def check(c: dict) -> int:
    up = int(c.get("PORT_FACE") or 20091)
    ours = int(c.get("PORT_OURS") or 8000)
    ok = True
    print(f"backend.bat : {'有' if BACKEND_BAT.exists() else '缺'}")
    print(f"secrets.bat : {'有' if SECRETS_BAT.exists() else '缺'}")
    try:
        from shared.ascii_tmp import candidates as _at_cands
        from shared.health_judge import ascii_verdict
        _at_d = ensure_ascii_tmp()
        _lv, _why = ascii_verdict(_at_d)
        if _lv == "fail":
            print(f"{'ASCII 临时目录':19s} : FAIL {_why}（{len(_at_cands())} 个候选全挂）")
            ok = False
        else:
            print(f"{'ASCII 临时目录':19s} : OK {_why}")
    except Exception as e:                                       # noqa: BLE001
        print(f"{'ASCII 临时目录':19s} : WARN 探测失败 {e}")
    for name, port in (("上游", up), ("服务端", ours)):
        st = port_listening(port)
        print(f"{name:6s} :{port}  {'LISTEN' if st else '--'}")
    for key in ("SHENYING_RECHECK_KEY", "SHENYING_TOKEN"):
        v = c.get(key) or ""
        print(f"{key:24s} {'已设' if v and 'change-me' not in v else '缺/仍是模板值'}")
    exe_s = SRC / "dist" / "ShenYingServer" / "ShenYingServer.exe"
    # 启动器在包里只放包根（同步脚本的 $excludeFiles 排了 DualGuard.exe，
    # 包内 程序\dist 下没有它），所以两处都要认，否则包里永远显示"缺"。
    exe_g = SRC / "dist" / "DualGuard.exe"
    if not exe_g.exists():
        exe_g = ROOT / "DualGuard.exe"
    print(f"ShenYingServer.exe : {'有' if exe_s.exists() else '缺'}")
    print(f"DualGuard.exe      : {'有' if exe_g.exists() else '缺'}")
    # 桌宠链：脚本 + ASR 三件模型（缺了监听还能起，但只打关键词、不出人话）
    for name, rel in (("mic_cue.py", r"tools\mic_cue.py"),
                      ("ball_state_host.py", r"tools\ball_state_host.py")):
        p = SRC / rel
        print(f"{name:19s} : {'有' if p.exists() else '缺'}")
    asr_dir = ROOT / "模型资源" / "asr"
    if not asr_dir.exists():  # 产品包里没有 协作记录，模型跟着宿主目录走
        asr_dir = ROOT / "模型" / "asr"
    for label, rel in (("ASR sensevoice", r"sensevoice\model.int8.onnx"),
                       ("ASR tokens", r"sensevoice\tokens.txt"),
                       ("VAD silero", r"vad\silero_vad.onnx")):
        p = asr_dir / rel
        size = size_str(p.stat().st_size) if p.exists() else "--"
        if p.exists():
            print(f"{label:19s} : 有 {size}")
        else:
            # 演示里"对方说了什么"全靠这三个文件；缺了只剩关键词匹配，讲不了"他说了什么"
            print(f"{label:19s} : 缺（桌宠转不出文字，只能打关键词）  {p}")
            ok = False
    # 模型：缺了不会报错，只会"某一轴静默失效"，所以必须逐个体检。
    # 2026-12-09 实测：藏掉 yunet.onnx 之后 --check 仍然 exit 0，等于没体检。
    # 上游套件在仓库外那条 junction 上；断了就是「上游代码不存在」，先自愈再体检
    suite = Path(ensure_suite_link(c.get("SUITE") or ""))
    link_ok = (suite / "rh-ai-detector" / "app.py").is_file()
    print(f"{'上游套件链接':19s} : {'OK' if link_ok else 'FAIL'} {suite}")
    ok = link_ok and ok
    rh_dir = suite / "rh-ai-detector"
    if not (rh_dir / "models").exists():  # 有的机器是套件 zip 原样解开的多一层
        alt = suite / "RealHuman-Detection-Suite-v2.1" / "RealHuman-Detection-Suite" / "rh-ai-detector"
        if (alt / "models").exists():
            rh_dir = alt
    # 2026-12-11（P3-2 模型瘦身）：发行包里 gend_feat.onnx 只留一份，落在
    # `dist\ShenYingServer\models\face\`（= exe 旁候选，generated_scorer 的第 3 级）。
    # 体检表原来只认 `程序\models\face\`，瘦身之后就会误报"缺"——这里按同样的
    # 优先级找第一个真实存在的路径。
    def _first(*cands):
        for c in cands:
            if c.exists():
                return c
        return cands[0]

    # 注意：这里是**启动器**（包根 DualGuard.exe），exe 目录是包根，不是服务端目录。
    # 服务端 exe 在 <包>\程序\dist\ShenYingServer\，模型跟着它走。
    _cand_dirs = [SRC / "models" / "face",
                  SRC / "dist" / "ShenYingServer" / "models" / "face"]
    if getattr(sys, "frozen", False):
        _exe = Path(sys.executable).resolve().parent
        _cand_dirs += [_exe / "models" / "face",
                       _exe / "程序" / "dist" / "ShenYingServer" / "models" / "face",
                       _exe / "dist" / "ShenYingServer" / "models" / "face"]
    gend_path = _first(*[_d / "gend_feat.onnx" for _d in _cand_dirs])
    head_path = _first(*[_d / "face_gen_head.npz" for _d in _cand_dirs])

    models = [
        ("YuNet 人脸检测", SRC / "models" / "yunet.onnx", "采集圈不到脸"),
        ("整脸生成特征", gend_path, "生成人脸这一轴失效"),
        ("生成人头部分支", head_path, "同上"),
        ("GenD 视觉鉴真", rh_dir / "models" / "vision" / "gend.onnx", "换脸判不了"),
        ("tropa 音频鉴真", rh_dir / "voice" / "models" / "tropa" / "model.onnx", "假声判不了"),
    ]
    for label, p, why in models:
        if p.exists():
            print(f"{label:19s} : 有 {size_str(p.stat().st_size)}")
        else:
            print(f"{label:19s} : 缺 → {why}  ({p})")
            ok = False
    ok = check_audio_source() and ok
    if port_listening(ours):
        good, msg = http_ok(f"http://127.0.0.1:{ours}/healthz")
        print(f"/healthz           : {'OK' if good else 'FAIL'} {_text_of(msg)}")
        ok = ok and good
        if good:
            try:
                import json as _json
                from shared.health_judge import front_verdict
                _h = _json.loads(msg[msg.index("{"):]) if "{" in msg else {}
                if "front_detector" in _h:
                    _lv, _why = front_verdict(_h.get("front_detector"), _h.get("degraded"))
                    if _lv != "ok":
                        print(f"本机检测器         : {'FAIL' if _lv == 'fail' else 'WARN'} {_why}")
                        if _lv == "fail":
                            ok = False
            except Exception:
                pass
    if port_listening(up):
        key = c.get("SHENYING_RECHECK_KEY") or ""
        good, msg = http_ok(f"http://127.0.0.1:{up}/api/health", {"X-API-Key": key})
        # 上游 200 只说明"活着"：它把人脸检测降级时会照样回 200（degraded=["front"]），
        # 以前自检就打 OK，结果"人脸鉴真全挂"也显示全绿（12-11 三方测试踩过）。
        if good:
            try:
                import json as _json
                from shared.health_judge import front_verdict
                _h = _json.loads(msg[msg.index("{"):]) if "{" in msg else {}
                _d = (_h.get("data") or {}).get("degraded") or []
                _det = (((_h.get("data") or {}).get("models") or {}).get("front") or {}).get("detector")
                _lv, _why = front_verdict(_det, _d)
                if _lv != "ok":
                    print(f"上游降级           : {'FAIL' if _lv == 'fail' else 'WARN'} {_why}"
                          f" —— degraded={_d or '(无)'} front.detector={_det or '?'}")
                    if _lv == "fail":
                        ok = False
            except Exception:
                pass
        print(f"上游 /api/health   : {'OK' if good else 'FAIL'} {_text_of(msg)}")
        ok = ok and good
    return 0 if ok else 1



def _console_guard(attach: bool = False) -> None:
    """打包成 GUI 版（console=False）后仍然要有输出：控制台 + 日志双写。

    attach=False（普通启动）：只用日志 —— 千万别 AttachConsole，否则会把启动它的
    bat/cmd 黑窗口一直占着不关（2026-12-10 晚实测：点了 X 还会留一个终端窗口，
    看起来就像"窗口反复弹出又关闭"）。
    attach=True（--check/--help 这类要看输出的）：挂到父控制台，输出直接打在那儿。
    """
    import ctypes
    console = None
    # 1) 被 bat/cmd 直接跑：挂父控制台（只在 --check 这类要看输出时做）
    try:
        if attach and ctypes.windll.kernel32.AttachConsole(0xFFFFFFFF):  # ATTACH_PARENT_PROCESS
            console = open("CONOUT$", "w", encoding="utf-8", errors="replace", buffering=1)
    except Exception:  # noqa: BLE001
        console = None
    # 2) 被重定向：`cmd /c "DualGuard.exe --check > check.log"` 时 GUI 版没有控制台，
    #    Python 的 sys.stdout 是 None，但命令行给的 stdout 句柄其实一直在。
    #    这里把它接回来（三方测试 P1-7：不然任何 CI/管道都拿不到输出）。
    if console is None:
        try:
            k32 = ctypes.windll.kernel32
            STD_OUTPUT_HANDLE = -11
            h = k32.GetStdHandle(STD_OUTPUT_HANDLE)
            invalid = h in (0, -1) or h == ctypes.c_void_p(-1).value
            if not invalid:
                ftype = k32.GetFileType(h)
                if ftype in (1, 3):          # FILE_TYPE_DISK / FILE_TYPE_PIPE
                    import msvcrt
                    fd = msvcrt.open_osfhandle(int(h), 0)
                    console = open(fd, "w", encoding="utf-8", errors="replace",
                                   buffering=1, closefd=False)
        except Exception:  # noqa: BLE001
            console = None
    log = None
    try:
        # 注意：_console_guard() 在 main() 之前跑，此时 ROOT/SRC 还没算出来（旧版用 ROOT
        # 直接 NameError，异常被吞掉 → 一个字的输出都没有）。这里按 exe/文件位置自己算。
        if getattr(sys, "frozen", False):
            base = Path(sys.executable).resolve().parent
        else:
            base = Path(__file__).resolve().parents[1]
        f = base / "程序" / "out" / "launcher_console.log"
        if not (base / "程序").exists():
            f = base / "out" / "launcher_console.log"
        f.parent.mkdir(parents=True, exist_ok=True)
        # 轮转：三方测试 P2-4 —— 原来只追加，跑久了会无限长。
        try:
            if f.exists() and f.stat().st_size > 2 * 1024 * 1024:
                old = f.with_suffix(".log.1")
                if old.exists():
                    old.unlink()
                f.rename(old)
        except OSError:
            pass
        log = open(f, "a", encoding="utf-8", errors="replace", buffering=1)
    except Exception:  # noqa: BLE001
        log = None

    class _Tee:
        def __init__(self, *streams):
            self._streams = [x for x in streams if x is not None]

        def write(self, data):
            for st in self._streams:
                try:
                    st.write(data)
                except Exception:  # noqa: BLE001
                    pass
            return len(data)

        def flush(self):
            for st in self._streams:
                try:
                    st.flush()
                except Exception:  # noqa: BLE001
                    pass

        def isatty(self):
            return False

    tee = _Tee(console, log)
    if tee._streams:
        sys.stdout = tee
        sys.stderr = tee


def size_str(n: int) -> str:
    """文件大小显示：小于 1MB 用 KB（一位小数），否则 MB。

    2026-12-11（2号 报 P3-3）：原来固定 `.0f}MB`，227KB 的 `models\yunet.onnx`
    在体检里显示成「有 0MB」，看起来像文件坏了。
    """
    if n < 1024 * 1024:
        return f"{n / 1024:.1f}KB"
    return f"{n / 1024 / 1024:.1f}MB"


def _keep_children(args) -> bool:
    """启动器退出时要不要把已起的子进程留着（2号 2026-12-11 P1-2）。

    单独抽成函数是为了能测：这段以前写在 `finally:` 里，只能靠"起一遍服务再看
    进程还在不在"来验证，代价太高，于是漏了整整两个月的 `--no-shell`。

    三种情况都该留：
      · `--keep`          —— 明说要留；
      · `--no-shell`      —— 本意是"只起进程，别开客户端窗口"，不是"起完就关"；
      · `--only X`        —— 只起一个就走，那个进程得活着，否则这条命令毫无意义。
    其余（默认起法、壳退出后自动收尾）才杀。
    """
    return bool(getattr(args, "keep", False)
                or getattr(args, "no_shell", False)
                or getattr(args, "only", None) is not None)


def main(argv: list[str] | None = None) -> int:
    _console_guard(attach=any(a in ('--check', '--help', '-h', '--dry-run', '--version')
                              for a in sys.argv[1:]))
    # 被重定向到文件时（4号 录屏、演示排障都这么跑）print 默认块缓冲，
    # 日志会一直空着直到进程退出 —— 排查时看不到"卡在哪一步"。
    # 顺带把重定向时的编码钉成 UTF-8：cmd 里 exe 输出是 GBK，用 PowerShell
    # 的 Out-File -Encoding utf8 接就会整片乱码（2026-12-09 实测）。
    try:
        sys.stdout.reconfigure(line_buffering=True, errors="replace")
        if not sys.stdout.isatty():
            sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="一键启动 DualGuard 三进程")
    ap.add_argument("--only", choices=["upstream", "server", "shell", "client", "pet", "ball"], help="只起一个")
    ap.add_argument("--manual", action="store_true", help="只打印命令，不执行")
    ap.add_argument("--check", action="store_true", help="只体检")
    ap.add_argument("--keep", action="store_true", help="壳退出后不杀后台服务")
    ap.add_argument("--no-shell", action="store_true", help="不起桌面壳（Electron 控制台）")
    ap.add_argument("--no-client", action="store_true", help="不起采集（只看前端时用）")
    ap.add_argument("--no-pet", action="store_true", help="不起桌宠监听（联调前端时不听音频）")
    ap.add_argument("--no-ball", action="store_true", help="不起悬浮球")
    ap.add_argument("--pet-no-gate", action="store_true",
                    help="桌宠不做会议门控（演示幕 5A 必须：外放合成音时人不在腾讯会议里）")
    ap.add_argument("--timeout", type=float, default=180.0, help="每个进程的等待上限（秒）")
    args = ap.parse_args()
    if not args.check:      # --check 自己会探一次并打一行，别重复
        ensure_ascii_tmp()  # 先定好 ASCII 临时目录，子进程继承环境变量

    if getattr(args, "pet_no_gate", False):
        os.environ["SHENYING_PET_NO_GATE"] = "1"

    c = cfg()
    if args.manual:
        manual(c)
        return 0
    if args.check:
        return check(c)

    ours = int(c.get("PORT_OURS") or 8000)
    base = f"http://127.0.0.1:{ours}/?bg=desktop"

    # 三方测试 P1-8：整套已经在跑时再双击，原来悄无声息地退出，用户以为点了没反应。
    # 这里明确说一句，并把已有的客户端窗口提到前台（壳自己是单实例，会自己聚焦）。
    # 第五轮 N5：启动窗口里三端口还没全 LISTEN，上面那条按端口的判断会漏，
    # 于是第二个启动器又起一套、两个实例抢端口，卡在「上游 :20091 180s 没 LISTEN」。
    # 这里用启动锁：谁先起谁持有，后来者只把已有窗口提上来。
    holder = _lock_holder()
    if args.only is None and holder:
        print("=" * 78)
        print(f"DualGuard 正在启动/已经在运行（pid={holder}），这一份不再重复启动。")
        print("        要重启就点 04-停止服务.bat，或者关掉客户端窗口让它自己退干净。")
        print("=" * 78)
        if not args.no_shell and not args.no_client:
            if shell_running():
                # 壳是单实例：再起一份只活 2 秒就退，日志里「只存活 2.2s」会让人
                # 以为出了问题（12-12 第六轮现场）。已经有窗口就直接跳过。
                print("[tip] 监控台已经在运行，没再起第二份；切到那个窗口就行")
            else:
                try:
                    start_shell(c, base, hold=True)
                except Exception:  # noqa: BLE001
                    pass
        # 12-12 实测：这一支走完 return 0 进程仍挂着（壳秒退后还有非守护线程吊着），
        # 任务管理器里会多留一个 DualGuard.exe。这条路本来就没活可干（服务在别人手里），
        # 直接结束进程，别留影子。
        print("[done] 已把窗口交给在运行的那一份，本进程退出。", flush=True)
        sys.stdout.flush()
        os._exit(0)
    _take_lock()

    try:
        # 判"已经在跑"只看**必须有**的两个端口：上游 + 服务端。
        # 别用 PORT_LIVE —— 那是 h5 活体口(20090)，正常启动根本不起，会导致这条捷径永不命中，
        # 于是第二个启动器照常起一遍、退出时还把第一个实例的服务全停了（12-11 实测）。
        # 也别再要求采集口 :8770 —— 12-12 实测：用户只开客户端、没点"开始采集"时 8770 不 LISTEN，
        # 这条捷径判定"没在跑"，第二个启动器起全套、把老的一路顶掉（老 8000/20091 被杀、端口换主，
        # 用户只看到界面短暂重连）。采集口是可选件，不能当必要条件。
        # 启动锁 launcher.lock 也不能当唯一依据：启动器把整套起完就退出，锁被 atexit 清掉。
        _up = [int(c.get(k) or d) for k, d in RUNNING_PORTS]
        # 只有「起整套」才走这条捷径：--only pet / --only shell 是单独补某个进程用的
        if args.only is None and all(port_listening(p) for p in _up):
            print("=" * 78)
            print("DualGuard 已经在运行了（:{} 都在 LISTEN），这一份不再重复启动。".format(
                " / :".join(str(p) for p in _up)))
            print("        要重启就点 04-停止服务.bat，或者关掉客户端窗口让它自己退干净。")
            print("=" * 78)
            if not args.no_shell and not args.no_client and args.only is None:
                if shell_running():
                    # 壳也是单实例：已经有窗口时再起一份只活 2 秒就退，
                    # 日志里那句「只存活 2.2s」会让人以为出了问题（12-12 现场）。
                    # 这里直接跳过，让用户知道窗口就在那儿。
                    print("[tip] 监控台已经在运行，没再起第二份；切到那个窗口就行")
                else:
                    try:
                        start_shell(c, base, hold=True)  # 会把已有窗口提到前台
                    except Exception:  # noqa: BLE001
                        pass
            return 0
    except Exception:  # noqa: BLE001
        pass
    # 走到这里说明不完整（例如只有一个端口在听）：下面会起全套并停掉残留进程。
    # 明确说一句，别让用户以为"只是把窗口提到前台"。
    try:
        _hint = partial_stack_warning(c)
        if _hint:
            print(_hint)
    except Exception:  # noqa: BLE001
        pass
    api_base = f"http://127.0.0.1:{ours}"
    started: list[subprocess.Popen] = []

    print("=" * 78)
    print("DualGuard 一键启动")
    print(f"套件: {c.get('SUITE')}")
    print(f"上游 :{c.get('PORT_FACE')}   服务端 :{ours}")
    print("=" * 78)

    try:
        # 顺序：**先 20091 再 8000**（检查单"坑 7"，12-09 实测：服务端先起而上游还没在听，
        # 复核/音频两条轴会按"上游不可达"判成未启用，日志只写"未启用"、界面一切正常）。
        # 12-10 复测：先起 8000 再起上游时 /healthz 也能恢复 remote（服务端是按需探测），
        # 但两条轴在"先起后起"上的表现不能靠运气 ⇒ 这里按老顺序起，并且**等上游真的
        # listening 再拉服务端**，双保险；起完再断言两轴（下面那段 [WARN]）。
        # 先把客户端窗口拉起来：窗口 2~3 秒就出来，服务和上游在后台继续起，
        # 界面上先显示"连接中"。12-10 主人反馈"启动变慢"——原来壳排在最后，
        # 要等上游(最多 25s)+服务端都就绪才出窗口。
        shell_proc = None
        if args.only is None and not args.no_shell and not args.no_client:
            shell_proc = start_shell(c, base, hold=False)

        # 采集控制口(:8770)不依赖服务端就能 LISTEN —— 提前拉起来，
        # 免得首屏先闪一句「采集控制口没开（8770）」再自己变好（12-10 主人反馈）。
        if args.only is None and not args.no_client:
            p = start_guarded("capture_host", "采集控制口", start_capture_host, c, api_base)
            if p:
                started.append(p)

        # 顺序仍是"先上游、等 LISTEN、再起服务端"，但**不再等两轴就绪**：
        # 12-10 实测：服务端启动探针在上游没起时会阻塞约 12 秒才绑定端口
        # （先起服务端反而把首屏拖到 19 秒），而它本身是按需探测 —— 上游起来后
        # 两轴会自己恢复成 remote（实测 25 秒内）。所以：上游 LISTEN 即可，
        # 两轴交给下面的轮询等。
        if args.only in (None, "upstream"):
            p = start_upstream(c, args.timeout)
            if p:
                started.append(p)
            if args.only is None:
                wait_port(int(c.get("PORT_FACE")), 25.0, "上游 : 20091")
        if args.only in (None, "server"):
            p = start_server(c, args.timeout)
            if p:
                started.append(p)

        if port_listening(ours):
            # 端口通了不等于能应答：exe 起来后还要几秒才 ready，轮询一会儿再判。
            good = False
            msg = ""
            for _ in range(30):
                good, msg = http_ok(f"http://127.0.0.1:{ours}/healthz")
                if good:
                    break
                time.sleep(1.0)
            print(f"[health] :{ours}/healthz -> {'OK' if good else 'FAIL'} {msg}")
            # 只看"端口通了"不够：复核轴/音频轴被静默关掉时，healthz 里
            # `recheck_backend` / `audio_recheck_backend` 会变成 off，而界面全绿。
            # 上游刚起时两轴可能还是 off（按需探测），给它最多 30 秒自己恢复。
            axes = {}
            for _ in range(15):
                axes = healthz_axes(f"http://127.0.0.1:{ours}/healthz")
                if axes and all(axes.get(k) == "remote" for k in ("recheck", "audio")):
                    break
                time.sleep(2.0)
            if axes:
                bad = [k for k in ("recheck", "audio") if axes.get(k) != "remote"]
                if bad:
                    print(f"[WARN] 复核轴未接上：{', '.join(f'{k}={axes.get(k)}' for k in bad)}"
                          f" —— 先确认上游 :{c.get('PORT_FACE')} 在跑，然后重启服务端（8000 只能由 2号 重启）")
                else:
                    print(f"[health] 两轴都在：recheck=remote audio=remote gen={axes.get('gen')}")
        else:
            print(f"[FAIL] 服务端没起来，壳会白屏。先看 {LOGDIR}\\launcher_server.log")

        # 桌宠与球放在壳之前：壳一起来就占住主线程等退出，
        # 这两件必须在它之前起好，否则演示时"壳开着但没人听"。
        # 采集控制口要在壳之前起：它才是把画面送进鉴真的那一段，
        # 壳只是给人看的控制台；壳一起来就 hold 住主线程等退出。
        if args.only == "client" and not args.no_client:
            if port_listening(ours):
                p = start_guarded("capture_host", "采集控制口", start_capture_host, c, api_base)
                if p:
                    started.append(p)
            else:
                print("[skip] 服务端没起，采集送不出帧")
        if args.only in (None, "pet") and not args.no_pet:
            if port_listening(ours):
                p = start_guarded("pet", "桌宠监听", start_pet, c, api_base)
                if p:
                    started.append(p)
            else:
                print("[skip] 服务端没起，桌宠起了也推不出事件")
        if args.only in (None, "ball") and not args.no_ball:
            if port_listening(ours):
                p = start_guarded("ball", "悬浮球", start_ball, c, api_base)
                if p:
                    started.append(p)
            else:
                print("[skip] 服务端没起，球没有状态可读")

        if args.only == "shell" and not args.no_shell:
            start_shell(c, base, hold=True)
        elif shell_proc is not None:
            print("[ok] 客户端已起来；启动器在此守候，关掉客户端就一起退")
            _shell_t0 = time.time()
            shell_proc.wait()
            _note_quick_exit(time.time() - _shell_t0)
    except KeyboardInterrupt:
        print("\n[中断] 收尾中…")
    finally:
        # 2026-12-11（2号 报 P1-2）：`--no-shell` 原来跑到这里会把刚起的服务端 /
        # 上游 / 桌宠 / 球**全部 terminate** —— 它的本意是"只起进程，别开客户端窗口"，
        # 不是"起完就关"。`--only X` 同理（起一个就走，进程得留下）。
        keep = _keep_children(args) or SHELL_QUICK_EXIT
        if keep and started:
            pids = ",".join(str(p.pid) for p in started if p.poll() is None)
            print(f"[keep] 已起的进程继续运行：pid={pids}")
        elif not args.keep:
            for p in started:
                if p.poll() is None:
                    print(f"[stop] pid={p.pid}")
                    try:
                        p.terminate()
                    except Exception:  # noqa: BLE001
                        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
