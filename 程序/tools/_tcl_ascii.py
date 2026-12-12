"""让 Python 的 Tk 在自己路径下找到 init.tcl。

现象（第三方 P1-4）：`…\运行环境\python311\python.exe 程序\tools\make_face_window.py` 抛
    TclError: Can't find a usable init.tcl in the following directories...
`Library\lib\tcl8.6\init.tcl` 是在的，但 Tcl 会把它的 `sys.prefix` 按非 UTF-8 解码，
拼出来的路径找不到文件（产品目录名是中文）。

做法：`import tkinter` **之前**把 `TCL_LIBRARY` / `TK_LIBRARY` 指到一个 ASCII 目录：
  * prefix 本来就是 ASCII → 什么都不做；
  * 否则把 `tcl8.6` / `tk8.6` **复制**过去（约 10MB，首次或版本变化时拷一次）。

为什么不建目录联接（2026-12-12 实测）：Tcl 8.6 不认 junction —— 同一路径下 Python 读
`init.tcl` 没问题，Tcl 仍报 `Can't find a usable init.tcl`；复制过去立刻正常。
落点也不再直接取 `%TEMP%`（中文用户名照样不行），统一走 `shared.ascii_tmp`。
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


def _ascii_root() -> "Path | None":
    """ASCII 且可写的落点目录（Tcl 库要真复制过去，不能只做联接）。"""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from shared.ascii_tmp import ascii_tmpdir          # noqa: PLC0415
        d = ascii_tmpdir()
        if d is not None:
            return d
    except Exception:                                     # noqa: BLE001
        pass
    return None


def ensure_tcl() -> bool:
    """把 Tcl/Tk 库放到 ASCII 目录再指过去；成功（或本来就不需要）返回 True。"""
    lib = Path(sys.prefix) / "Library" / "lib"
    tcl = lib / "tcl8.6"
    tk_lib = lib / "tk8.6"
    if not tcl.is_dir():
        return False
    if str(lib).isascii():
        os.environ.setdefault("TCL_LIBRARY", str(tcl))
        os.environ.setdefault("TK_LIBRARY", str(tk_lib))
        return True
    dst_root = _ascii_root()
    if dst_root is None:
        print("[tcl] [WARN] 找不到 ASCII 且可写的目录，Tk 靶子窗可能起不来", flush=True)
        return False
    for src in (tcl, tk_lib):
        if not src.is_dir():
            continue
        dst = dst_root / src.name
        need = (not dst.is_dir()) or ((src is tcl) and not (dst / "init.tcl").is_file())
        if not need:
            continue
        try:
            if dst.exists():
                shutil.rmtree(dst, ignore_errors=True)
            shutil.copytree(src, dst)
        except OSError as e:                              # noqa: BLE001
            print(f"[tcl] 复制 {src.name} 到 {dst} 失败：{e}", flush=True)
            return False
    os.environ["TCL_LIBRARY"] = str(dst_root / "tcl8.6")
    if (dst_root / "tk8.6").is_dir():
        os.environ["TK_LIBRARY"] = str(dst_root / "tk8.6")
    return True
