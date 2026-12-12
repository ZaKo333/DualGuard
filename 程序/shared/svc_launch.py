"""从客户端（含打包后的 exe）按需拉起整套服务。

为什么放在 shared：exe 是 GUI 程序，本身没有控制台；它需要的是"弹一个窗口跑
svc_host.py，剩下的都在那个窗口里"，这段定位逻辑客户端和工具都要用。

定位规则：
1. 服务端端口已经有人监听 → 直接认为在跑，不再起第二份（重复起会抢端口/吃显存）；
2. 从可执行文件/本文件往上找 `tools\\svc_host.py`，最多退 4 级——
   exe 在 `程序\\dist\\ShenYingGuard\\` 下，退两级就到 `程序`；
3. exe 被搬到别处（找不到 svc_host.py）→ 返回一句人话，让用户先跑 03-启动服务.bat。
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
from pathlib import Path

CREATE_NEW_CONSOLE = 0x00000010


def _read_bat(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for raw in path.read_text(encoding="gbk", errors="replace").splitlines():
        line = raw.strip()
        if not line.lower().startswith("set "):
            continue
        body = line[4:].strip().strip('"')
        if "=" not in body:
            continue
        k, v = body.split("=", 1)
        if k.strip().isidentifier():
            out[k.strip()] = v.strip()
    return out


def find_repo() -> Path | None:
    """找到含 tools\\svc_host.py 的项目目录（程序）。"""
    starts = []
    if getattr(sys, "frozen", False):
        starts.append(Path(sys.executable).resolve().parent)
    starts.append(Path(__file__).resolve().parent)
    for start in starts:
        cur = start
        for _ in range(4):
            if (cur / "tools" / "svc_host.py").exists():
                return cur
            if cur.parent == cur:
                break
            cur = cur.parent
    return None


def _port_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def ensure_services(log=print) -> tuple[bool, str]:
    """确保服务在跑。返回 (ok, 说明)。ok=True 表示"要么已在跑、要么已拉起"。"""
    repo = find_repo()
    if repo is None:
        msg = "找不到 tools\\svc_host.py：exe 被移出项目目录了，请先双击 03-启动服务.bat"
        log(msg)
        return False, msg

    backend = _read_bat(repo / "configs" / "backend.bat")
    port_ours = int(backend.get("PORT_OURS", "8000"))
    if _port_open(port_ours):
        log(f"服务端已在运行（{port_ours}），不再重复启动")
        return True, "already"

    secrets = _read_bat(repo / "secrets.bat")
    py_sy = secrets.get("PY_SY") or secrets.get("PY") or ""
    if not py_sy or not Path(py_sy).exists():
        msg = "secrets.bat 里没有可用的 PY_SY，无法自动起服务；请先双击 03-启动服务.bat"
        log(msg)
        return False, msg

    cmd = [py_sy, str(repo / "tools" / "svc_host.py")]
    log("正在打开服务窗口（上游 2.4GB 权重，约 60~90 秒）…")
    try:
        subprocess.Popen(
            cmd,
            cwd=str(repo),
            creationflags=CREATE_NEW_CONSOLE,
            close_fds=True,
            env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1",
                 "PYTHONNOUSERSITE": "1"},
        )
    except Exception as exc:  # noqa: BLE001
        msg = f"起服务失败：{exc}"
        log(msg)
        return False, msg
    return True, "spawned"
