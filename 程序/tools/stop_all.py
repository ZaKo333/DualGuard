# -*- coding: utf-8 -*-
"""一键收尾：把 DualGuard 的后台进程全部停掉。

用途：客户端窗口点 X 时由 Electron 调用（也给人手工用）。

停的东西（按顺序）：
  1. 桌宠监听  mic_cue.py     （程序\\out\\pet.pid + 命令行扫描兜底）
  2. 悬浮球    ball_state_host（程序\\out\\ball.pid + 命令行扫描兜底）
  3. 采集控制  capture_host   （:8770 的占用进程）
  4. 服务端    ShenYingServer （:8000 的占用进程）
  5. 上游引擎  :20091         （加 --keep-upstream 可保留）

只动这几个目标，按命令行/端口匹配，绝不按进程名批量杀。
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

PROG = Path(__file__).resolve().parents[1]          # …\程序
OUT = PROG / "out"

PORTS = {"capture": 8770, "server": 8000, "upstream": 20091}



# ---- 子进程一律不弹黑窗口 -------------------------------------------------
# 2026-12-10 实测：点 X 后 2~3 秒会闪一个 "C:\WINDOWS\System32\WindowsPowerShell"
# 窗口 —— 就是下面这些 powershell / netstat / taskkill 调用在抢控制台。
# CREATE_NO_WINDOW 让它们完全静默；不加的话控制台程序每次都会开一个窗口。
_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _run(cmd, **kw):
    if os.name == "nt":
        kw.setdefault("creationflags", _NO_WINDOW)
    return subprocess.run(cmd, **kw)

def log(msg: str) -> None:
    print(f"[stop] {msg}", flush=True)


PY_NAMES = ("python.exe", "pythonw.exe")


def _pids_by_cmdline(markers: tuple[str, ...]) -> list[int]:
    """按命令行关键字找 pid（不依赖 psutil）。

    只认 python/pythonw 进程，且命令行里真的在跑那个脚本 —— 否则会把命令行里
    恰好含 "mic_cue.py" 字样的 DeepSeek Harness / powershell 外壳一起杀掉。
    """
    try:
        out = _run(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_Process | Select-Object ProcessId,Name,CommandLine | ConvertTo-Json -Compress"],
            capture_output=True, text=True, timeout=25,
        ).stdout
        rows = json.loads(out or "[]")
    except Exception:  # noqa: BLE001
        return []
    if isinstance(rows, dict):
        rows = [rows]
    hit: list[int] = []
    for r in rows:
        cmd = (r.get("CommandLine") or "")
        name = (r.get("Name") or "").lower()
        if name not in PY_NAMES:
            continue
        if "DeepSeek Harness" in cmd or "powershell" in cmd.lower():
            continue
        if any(m in cmd for m in markers):
            try:
                hit.append(int(r["ProcessId"]))
            except (KeyError, TypeError, ValueError):
                pass
    return hit


def _pids_by_image(name: str) -> list[int]:
    """按镜像名找进程。

    第五轮 N1：服务端 accept 抛 WinError 64 之后会「端口没了、进程还活着」，
    只按端口找就漏掉它——04 停完看着干净，下次启动却起不来，反复累积僵尸。
    """
    try:
        out = _run(["powershell", "-NoProfile", "-Command",
                    f"Get-Process -Name '{name}' -ErrorAction SilentlyContinue | "
                    "Select-Object -ExpandProperty Id"],
                   capture_output=True, text=True, timeout=20)
    except Exception:
        return []
    pids = []
    for line in (out.stdout or "").splitlines():
        line = line.strip()
        if line.isdigit():
            pids.append(int(line))
    return pids


def _pid_on_port(port: int) -> int | None:
    try:
        out = _run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True, timeout=20).stdout
    except Exception:  # noqa: BLE001
        return None
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[3].upper() == "LISTENING" and parts[1].endswith(f":{port}"):
            try:
                return int(parts[4])
            except ValueError:
                return None
    return None


def _alive(pid: int) -> bool:
    PROCESS_QUERY_LIMITED = 0x1000
    h = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED, False, int(pid))
    if not h:
        return False
    try:
        code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
        return code.value == 259  # STILL_ACTIVE
    finally:
        ctypes.windll.kernel32.CloseHandle(h)


def _kill(pid: int) -> bool:
    if not _alive(pid):
        return False
    _run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, text=True, timeout=20)
    for _ in range(20):
        if not _alive(pid):
            return True
        time.sleep(0.1)
    return not _alive(pid)


def _pid_file(name: str, markers: tuple[str, ...]) -> list[int]:
    pids: list[int] = []
    f = OUT / name
    if f.exists():
        try:
            pids.append(int(re.sub(r"\D", "", f.read_text(encoding="ascii", errors="ignore")) or "0"))
        except ValueError:
            pass
    pids.extend(_pids_by_cmdline(markers))
    return sorted({p for p in pids if p and _alive(p)})


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="停掉 DualGuard 的后台进程")
    ap.add_argument("--keep-upstream", action="store_true", help="保留 :20091 上游引擎")
    ap.add_argument("--quiet", action="store_true", help="只在出错时说话")
    ap.add_argument("--dry-run", action="store_true", help="只报告，不杀")
    ap.add_argument("--delay", type=float, default=0.0,
                    help="动手前先等这么多秒（客户端点 X 时用它等壳自己退干净，"
                         "否则杀子进程会把还在收尾的壳一起带崩）")
    args = ap.parse_args(argv)

    if args.delay > 0:
        time.sleep(args.delay)

    say = (lambda m: None) if args.quiet else log
    jobs: list[tuple[str, list[int]]] = [
        ("桌宠", _pid_file("pet.pid", ("mic_cue.py",))),
        ("悬浮球", _pid_file("ball.pid", ("ball_state_host",))),
        ("采集口", [p for p in [_pid_on_port(PORTS["capture"])] if p]),
        ("服务端", [p for p in [_pid_on_port(PORTS["server"])] if p]),
        # 端口没了但镜像还在 → 一并收掉（同一个 exe 可能只剩僵尸）
        ("服务端(镜像)", [p for p in _pids_by_image("ShenYingServer")]),
    ]
    if not args.keep_upstream:
        jobs.append(("上游", [p for p in [_pid_on_port(PORTS["upstream"])] if p]))

    stopped = 0
    for label, pids in jobs:
        if not pids:
            say(f"{label}: 没在跑")
            continue
        for pid in pids:
            if args.dry_run:
                say(f"{label}: 会停 pid={pid}")
                continue
            ok = _kill(pid)
            say(f"{label}: pid={pid} {'已停' if ok else '没停掉（可能已退出）'}")
            stopped += int(ok)

    for pidf in ("pet.pid", "ball.pid"):
        f = OUT / pidf
        if f.exists() and not args.dry_run:
            f.unlink(missing_ok=True)

    if not args.quiet:
        log(f"完成：停掉 {stopped} 个进程" if stopped else "完成：没有需要停的进程")
    # 第五轮 N8 附带：svc_host / 启动器被强杀时来不及删自己的锁文件，
    # 下一次启动会被一句「已经有一个服务窗口在运行」挡在门外（12-12 实测）。
    # 停服务就是「确认没人占端口了」，顺手把锁清掉。
    for name in (".svc_host.pid", "launcher.lock"):
        f = OUT / name
        try:
            if f.exists():
                f.unlink()
                say(f"已清锁文件 {name}")
        except OSError as exc:                       # noqa: BLE001
            say(f"锁文件 {name} 没清掉：{exc}", "warn")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
