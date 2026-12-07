"""声影鉴真 · 服务端打包入口（ShenYingServer.exe）。

PyInstaller 用本文件做入口，替代 `python -m uvicorn server.api.main:app`。
启动前先从 exe 同级（或源码树）读 configs/backend.bat + secrets.bat，把
SHENYING_* 环境变量补上，再拉起 uvicorn——这样打包出的 exe 双击即用，
注入的环境变量与 tools/svc_host.py 起"我们的服务端"时保持一致。
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

# Windows 控制台默认 GBK(cp936)，print emoji(⚠/✓ 等)会抛 UnicodeEncodeError 导致
# 启动中断。源码运行与打包后(console=True)都要把 stdout/stderr 切到 UTF-8。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass


def _read_bat(path: Path) -> dict[str, str]:
    """解析 `set "K=V"` 与 `set K=V`（GBK，兼容 UTF-8），逻辑与 svc_host 一致。"""
    out: dict[str, str] = {}
    if not path.exists():
        return out
    try:
        text = path.read_text(encoding="gbk", errors="replace")
    except Exception:  # noqa: BLE001
        text = path.read_text(encoding="utf-8", errors="replace")
    for raw in text.splitlines():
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


def _boot_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent  # 素材与源码/


def _load_env() -> None:
    root = _boot_root()
    backend = _read_bat(root / "configs" / "backend.bat")
    secrets = _read_bat(root / "secrets.bat")

    # 兜底默认值与 configs/backend.bat、configs/server.yaml 一致（v2.1 = 2009x）。
    port_face = int(backend.get("PORT_FACE", "20091"))
    port_voice = port_face if backend.get("SINGLE_UPSTREAM", "1") != "0" \
        else int(backend.get("PORT_VOICE", "20092"))
    port_ours = int(backend.get("PORT_OURS", "8000"))
    token = secrets.get("SHENYING_TOKEN", "dev-token")
    key = secrets.get("SHENYING_RECHECK_KEY", "")
    akey = secrets.get("SHENYING_AUDIO_RECHECK_KEY", key)

    env = {
        "SHENYING_TOKEN": token,
        "SHENYING_FACE_BACKEND": "recheck",
        "SHENYING_RECHECK_URL": f"http://127.0.0.1:{port_face}",
        "SHENYING_RECHECK_KEY": key,
        "SHENYING_AUDIO_RECHECK_URL": f"http://127.0.0.1:{port_voice}",
        "SHENYING_AUDIO_RECHECK_KEY": akey,
    }
    # 已有环境变量不覆盖（svc_host 已注入时保持原样）
    for k, v in env.items():
        if v and not os.environ.get(k):
            os.environ[k] = v
    os.environ.setdefault("SHENYING_PORT", str(port_ours))


def main() -> int:
    _load_env()
    import uvicorn

    from server.api.main import app

    host = os.environ.get("SHENYING_HOST", "127.0.0.1")
    port = int(os.environ.get("SHENYING_PORT", "8000"))
    print(f"[ShenYingServer] 服务已启动：http://{host}:{port}/  （网页面板同源）", flush=True)
    uvicorn.run(app, host=host, port=port, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())
