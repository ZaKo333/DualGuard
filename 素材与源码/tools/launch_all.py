"""一键启动：上游鉴真(20091) + 服务端(8000) + 桌面壳(ShenYingGuard.exe)。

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
    python 素材与源码/tools/launch_all.py                 # 全起（推荐：双击 DualGuard.exe 等价）
    python 素材与源码/tools/launch_all.py --manual         # 只打印三条命令 + 代码地址
    python 素材与源码/tools/launch_all.py --only server    # 只起服务端
    python 素材与源码/tools/launch_all.py --check          # 只体检，不起任何进程
    python 素材与源码/tools/launch_all.py --keep           # 壳关掉后不杀后台服务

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
import subprocess
import sys
import time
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

HERE = Path(__file__).resolve().parent          # 素材与源码/tools（源码）或 _MEIPASS/tools（打包）
if getattr(sys, "frozen", False):
    # 打包成 DualGuard.exe 后：exe 放 素材与源码/dist/ 下，所以 SRC = exe 的上一级
    _exe_dir = Path(sys.executable).resolve().parent
    SRC = _exe_dir.parent if _exe_dir.name.lower() == "dist" else _exe_dir
    ROOT = SRC.parent
else:
    SRC = HERE.parent                            # 素材与源码/
    ROOT = SRC.parent                            # 项目根
LOGDIR = SRC / "out"
BACKEND_BAT = SRC / "configs" / "backend.bat"
SECRETS_BAT = SRC / "secrets.bat"

# 三个被编排的进程（代码地址写在这里，方便别人对着看）
SERVICES = {
    "upstream": {
        "label": "上游鉴真（GenD 视觉 + tropa 音频）",
        "code": r"鉴真模型2\RealHuman-Detection-Suite-v2.1\RealHuman-Detection-Suite\rh-ai-detector\app.py",
        "launched_by": r"素材与源码\start_all.bat（第 93/98 行）或本脚本 start_upstream()",
    },
    "server": {
        "label": "后端 API（FastAPI / uvicorn）",
        "code": r"素材与源码\server\api\main.py",
        "launched_by": r"素材与源码\start_all.bat（第 106 行）或 dist\ShenYingServer\ShenYingServer.exe",
    },
    "shell": {
        "label": "桌面壳（Electron，加载 web/index.html）",
        "code": r"前端整合V3\ui-shell\main.js",
        "launched_by": r"dist\ShenYingGuard\ShenYingGuard.exe",
    },
}

SET_RE = re.compile(r'^\s*set\s+"?([A-Za-z_][A-Za-z0-9_]*)=([^"]*)"?\s*$')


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
        out[k] = v
    return out


def cfg() -> dict:
    """合并 backend.bat + secrets.bat + 环境变量（环境变量优先，和 start_all 一致）。

    backend.bat 只写 SUITE 和三个端口，PY_RHAI / PY_SY / PORT_OURS 走 start_all 的默认值：
    用 %USERPROFILE% 推 conda 环境路径，不写死本机用户名（别人 clone 也能直接起）。
    """
    v = read_bat_vars(BACKEND_BAT)
    v.update(read_bat_vars(SECRETS_BAT))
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
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.Popen(cmd, cwd=str(cwd), env=env, stdout=log, stderr=subprocess.STDOUT, creationflags=flags)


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


def start_upstream(c: dict, wait: float) -> subprocess.Popen | None:
    port = int(c.get("PORT_FACE") or 20091)
    if port_listening(port):
        print(f"[skip] 上游已在 :{port} LISTEN（不是我起的，退出时不动它）")
        stale_hint(f"http://127.0.0.1:{port}/api/health", "上游")
        return None
    py = c.get("PY_RHAI") or ""
    suite = c.get("SUITE") or ""
    if not py or not Path(py).exists():
        print(f"[FAIL] 上游解释器不存在：{py or '(backend.bat 里没有 PY_RHAI)'}")
        return None
    svc = Path(suite) / "rh-ai-detector"
    if not (svc / "app.py").exists():
        print(f"[FAIL] 上游代码不存在：{svc / 'app.py'}（backend.bat 的 SUITE 指向 {suite}）")
        return None
    env = {
        "PYTHONPATH": str(SRC / "_windows_shim"),
        "RHAI_API_KEY": c.get("SHENYING_RECHECK_KEY") or "",
        "RHAI_PORT": port,
        "RHAI_INTRA_THREADS": "6",
    }
    p = spawn("upstream", [py, "app.py"], svc, env)
    wait_port(port, wait, "上游")
    return p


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
        "SHENYING_RECHECK_URL": f"http://127.0.0.1:{up}",
        "SHENYING_RECHECK_KEY": c.get("SHENYING_RECHECK_KEY") or "",
        "SHENYING_AUDIO_RECHECK_URL": f"http://127.0.0.1:{up}",
        "SHENYING_AUDIO_RECHECK_KEY": c.get("SHENYING_AUDIO_RECHECK_KEY") or c.get("SHENYING_RECHECK_KEY") or "",
    }
    exe = SRC / "dist" / "ShenYingServer" / "ShenYingServer.exe"
    if exe.exists():
        p = spawn("server", [str(exe)], exe.parent, env)
    else:
        py = c.get("PY_SY") or sys.executable
        print(f"[warn] 没有 {exe}，退回源码模式：{py} -m uvicorn ...")
        p = spawn("server", [py, "-m", "uvicorn", "server.api.main:app",
                             "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
                  SRC, env)
    wait_port(port, wait, "服务端")
    return p


def start_shell(c: dict, base: str, hold: bool) -> subprocess.Popen | None:
    exe = SRC / "dist" / "ShenYingGuard" / "ShenYingGuard.exe"
    if not exe.exists():
        print(f"[FAIL] 壳不存在：{exe}")
        return None
    # 方案 A（5号 8bb833a）：壳 loadFile 本地 web/index.html，只把后端地址当接口。
    # 所以这里给 SHENYING_API，**不能给 SHENYING_URL** —— 那个变量是"回退到从 HTTP 取页面"的开关，
    # 而 1号 0ab7a12 之后 8000 不再托管页面（/index.html 是 404），设了只会开出 404 页。
    env = {"SHENYING_API": base.rstrip("/")}
    p = spawn("shell", [str(exe)], exe.parent, env)
    if hold:
        print("[hold] 等壳退出（关掉窗口即收尾；Ctrl+C 也可以）")
        try:
            p.wait()
        except KeyboardInterrupt:
            pass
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

[3] 桌面壳          代码 {SERVICES['shell']['code']}
    set SHENYING_API=http://127.0.0.1:{ours}
    "{SRC}\\dist\\ShenYingGuard\\ShenYingGuard.exe"
    （壳 loadFile 本地 web/index.html；地址只当接口用，别设 SHENYING_URL）
""")


def check(c: dict) -> int:
    up = int(c.get("PORT_FACE") or 20091)
    ours = int(c.get("PORT_OURS") or 8000)
    ok = True
    print(f"backend.bat : {'有' if BACKEND_BAT.exists() else '缺'}")
    print(f"secrets.bat : {'有' if SECRETS_BAT.exists() else '缺'}")
    for name, port in (("上游", up), ("服务端", ours)):
        st = port_listening(port)
        print(f"{name:6s} :{port}  {'LISTEN' if st else '--'}")
    for key in ("SHENYING_RECHECK_KEY", "SHENYING_TOKEN"):
        v = c.get(key) or ""
        print(f"{key:24s} {'已设' if v and 'change-me' not in v else '缺/仍是模板值'}")
    exe_s = SRC / "dist" / "ShenYingServer" / "ShenYingServer.exe"
    exe_g = SRC / "dist" / "ShenYingGuard" / "ShenYingGuard.exe"
    print(f"ShenYingServer.exe : {'有' if exe_s.exists() else '缺'}")
    print(f"ShenYingGuard.exe  : {'有' if exe_g.exists() else '缺'}")
    if port_listening(ours):
        good, msg = http_ok(f"http://127.0.0.1:{ours}/healthz")
        print(f"/healthz           : {'OK' if good else 'FAIL'} {msg}")
        ok = ok and good
    if port_listening(up):
        key = c.get("SHENYING_RECHECK_KEY") or ""
        good, msg = http_ok(f"http://127.0.0.1:{up}/api/health", {"X-API-Key": key})
        print(f"上游 /api/health   : {'OK' if good else 'FAIL'} {msg}")
        ok = ok and good
    return 0 if ok else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="一键启动 DualGuard 三进程")
    ap.add_argument("--only", choices=["upstream", "server", "shell"], help="只起一个")
    ap.add_argument("--manual", action="store_true", help="只打印命令，不执行")
    ap.add_argument("--check", action="store_true", help="只体检")
    ap.add_argument("--keep", action="store_true", help="壳退出后不杀后台服务")
    ap.add_argument("--no-shell", action="store_true", help="不起桌面壳")
    ap.add_argument("--timeout", type=float, default=180.0, help="每个进程的等待上限（秒）")
    args = ap.parse_args()

    c = cfg()
    if args.manual:
        manual(c)
        return 0
    if args.check:
        return check(c)

    ours = int(c.get("PORT_OURS") or 8000)
    base = f"http://127.0.0.1:{ours}/?bg=desktop"
    started: list[subprocess.Popen] = []

    print("=" * 78)
    print("DualGuard 一键启动")
    print(f"套件: {c.get('SUITE')}")
    print(f"上游 :{c.get('PORT_FACE')}   服务端 :{ours}")
    print("=" * 78)

    try:
        if args.only in (None, "upstream"):
            p = start_upstream(c, args.timeout)
            if p:
                started.append(p)
        if args.only in (None, "server"):
            p = start_server(c, args.timeout)
            if p:
                started.append(p)

        if port_listening(ours):
            good, msg = http_ok(f"http://127.0.0.1:{ours}/healthz")
            print(f"[health] :{ours}/healthz -> {'OK' if good else 'FAIL'} {msg}")
        else:
            print(f"[FAIL] 服务端没起来，壳会白屏。先看 {LOGDIR}\\launcher_server.log")

        if args.only in (None, "shell") and not args.no_shell:
            start_shell(c, base, hold=True)
    except KeyboardInterrupt:
        print("\n[中断] 收尾中…")
    finally:
        if not args.keep:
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
