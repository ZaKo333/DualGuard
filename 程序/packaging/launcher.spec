# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller：把 tools/launch_all.py 打成 程序/dist/DualGuard.exe。

为什么是 onefile + console
--------------------------
* onefile：演示机上只要一个 6~10MB 的 exe，不拖一堆 _internal。
* console=True：演示时要能指着窗口讲"上游在加载模型、服务端已就绪"，
  而且出问题第一时间能看到 [FAIL]/[timeout] 行；比起静默失败，能看见更值钱。

注意：本 exe **不包含任何模型**，它只负责按 configs/backend.bat 的端口/解释器
把三个进程拉起来。模型仍在 鉴真模型/（走 Release 附件），conda 环境在演示机上。
"""

from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules


def _find_src() -> Path:
    """找到含 tools/launch_all.py 的 程序/ 目录。

    PyInstaller 在不同版本下把 SPECPATH 解释成 spec 的目录或它的父目录，
    与其猜，不如从 spec 位置和当前工作目录往上找。
    """
    seeds = []
    try:
        seeds.append(Path(SPECPATH).resolve())          # noqa: F821 - PyInstaller 注入
    except NameError:
        pass
    seeds.append(Path.cwd())
    for seed in seeds:
        for cand in (seed, seed / "程序", seed.parent, seed.parent / "程序",
                     seed.parent.parent / "程序"):
            if (cand / "tools" / "launch_all.py").exists():
                return cand
    raise SystemExit(f"找不到 tools/launch_all.py；seeds={seeds}")


SRC = _find_src()
ENTRY = SRC / "tools" / "launch_all.py"

# 2026-12-12：PyInstaller 的依赖分析看不到 `_ctypes` 对 libffi 的动态依赖。
# 打包机上少一个 ffi-8.dll，exe 一启动就 `ImportError: DLL load failed while importing
# _ctypes`，而 console=False 时既不打印也退不掉（进程挂住、--check 永远等不到结束）。
hiddenimports = collect_submodules("urllib") + ["json", "socket", "_ctypes"]


def _ffi_dlls():
    """把 Python 安装目录里的 ffi-*.dll 一起收进包（onefile 会随 exe 解包）。"""
    import sysconfig

    out, seen = [], set()
    roots = [sysconfig.get_paths().get("platstdlib"), sysconfig.get_paths().get("stdlib")]
    for root in roots:
        if not root:
            continue
        base = Path(root)
        if not base.is_dir():
            continue
        for pat in ("ffi-8.dll", "ffi-7.dll", "ffi.dll"):
            p = base / pat
            if p.is_file() and p.name.lower() not in seen:
                seen.add(p.name.lower())
                out.append((str(p), "."))
    return out

a = Analysis(
    [str(ENTRY)],
    pathex=[str(SRC)],
    binaries=_ffi_dlls(),
    datas=[],
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "numpy", "torch", "cv2", "PIL"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="DualGuard",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,   # 双击不再弹黑窗口；输出由 launch_all._console_guard() 接管（--check 会挂到父控制台）
    disable_windowed_traceback=False,
    icon=None,
)
