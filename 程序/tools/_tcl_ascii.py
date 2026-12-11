"""让随包 Python 的 Tk 能在中文路径下找到 init.tcl。

现象（第四轮 P1-4）：`运行环境\python311\python.exe 程序\tools\make_face_window.py` 报
    TclError: Can't find a usable init.tcl in the following directories...
而 `Library\lib\tcl8.6\init.tcl` 就在那儿 —— Tcl 把含中文的 `sys.prefix` 按非 UTF-8 解码，
拼出来的路径找不到文件。

做法：在 `import tkinter` **之前**把 `TCL_LIBRARY` / `TK_LIBRARY` 指向一个纯 ASCII 的
目录联接（junction，`mklink /J` 不需要管理员权限）。prefix 本来就是 ASCII 时什么都不做。
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path


def _ascii_link(target: Path, name: str) -> Path | None:
    base = Path(os.environ.get("TEMP") or tempfile.gettempdir())
    link = base / name
    if link.exists():
        return link
    try:
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                       capture_output=True, timeout=20)   # 别用 text=True：cmd 输出是 GBK 字节
    except Exception:  # noqa: BLE001
        return None
    return link if link.exists() else None


def ensure_tcl() -> bool:
    """把 TCL_LIBRARY/TK_LIBRARY 指到 ASCII 路径；成功（或本来就不需要）返回 True。"""
    lib = Path(sys.prefix) / "Library" / "lib"
    tcl = lib / "tcl8.6"
    tk_lib = lib / "tk8.6"
    if not tcl.is_dir():
        return False
    if str(lib).isascii():
        os.environ.setdefault("TCL_LIBRARY", str(tcl))
        os.environ.setdefault("TK_LIBRARY", str(tk_lib))
        return True
    link = _ascii_link(lib, "dg_py_tcl_lib")
    if link is None:
        return False
    os.environ["TCL_LIBRARY"] = str(link / "tcl8.6")
    if (link / "tk8.6").is_dir():
        os.environ["TK_LIBRARY"] = str(link / "tk8.6")
    return True
