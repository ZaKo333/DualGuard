"""冻结成 exe 之后的运行环境硬化。

为什么需要这个模块：
    Windows 的 DLL 搜索是"先到先得"。如果进程里已经加载了一份旧版 OpenSSL
    （典型场景：从已激活 conda 的终端或快捷方式启动 exe，PATH 里有 anaconda
    自带的 libcrypto-3-x64.dll 3.0.x），后面 `_ssl.pyd` 导入时会按**基名**命
    中那份旧 DLL，于是报：

        无法定位程序输入点 X509_STORE_get1_objects 于动态链接库 _ssl.pyd 上

    （`X509_STORE_get1_objects` 是 OpenSSL 3.5 才有的符号，3.0.x 里没有。）

修法不是"再加一次搜索路径"，而是**抢先用绝对路径把随包的那份加载进进程**：
同名模块已经在进程里，后续 LoadLibrary 按基名解析就会复用这一份，PATH 抢不
过去。所以这里用 ctypes 按完整路径预加载，而不是只调 os.add_dll_directory。

调用位置：`client/__init__.py` 顶部（早于 websockets / ssl 的任何导入），
命令行入口 `client.app` 也走同一个包导入，因此一处覆盖两处。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# 顺序有讲究：libssl 依赖 libcrypto，先加载被依赖方，Windows 才会按已加载的
# 那份去满足 libssl 的导入，而不是各自再去找一次。
_NATIVE_DEPS = ("libcrypto-3-x64.dll", "libssl-3-x64.dll")

_done = False


def bundle_dir() -> Path | None:
    """返回冻结后的随包目录；非冻结环境返回 None。"""
    if not getattr(sys, "frozen", False):
        return None
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:  # onefile 模式解压目录
        return Path(meipass)
    return Path(sys.executable).resolve().parent / "_internal"  # onedir 模式


def pin_native_deps(verbose: bool = False) -> list[str]:
    """把随包的 OpenSSL 提前按绝对路径加载，返回成功加载的模块名。

    失败不抛异常：最坏情况退回到原行为（可能报入口点错误），但绝不能让启动
    因为"加固失败"而直接崩掉——那会把可诊断的问题变成不可诊断的问题。
    """
    global _done
    if _done:
        return []
    _done = True

    base = bundle_dir()
    if base is None:
        return []

    loaded: list[str] = []
    if hasattr(os, "add_dll_directory") and base.is_dir():
        try:
            os.add_dll_directory(str(base))
        except OSError:
            pass

    import ctypes

    for name in _NATIVE_DEPS:
        path = base / name
        if not path.is_file():
            continue
        try:
            ctypes.WinDLL(str(path))
            loaded.append(name)
        except OSError as exc:  # pragma: no cover - 只在打包环境发生
            if verbose:
                print(f"[boot] 预加载 {name} 失败：{exc}", file=sys.stderr)
    if verbose and loaded:
        print(f"[boot] 已锁定随包 OpenSSL：{', '.join(loaded)}", file=sys.stderr)
    return loaded
