# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置：生成单文件、无控制台的 DualGuard.exe。"""

from pathlib import Path

from PyInstaller.utils.hooks import collect_all

HERE = Path(SPECPATH).parent
LIB = HERE / "build_tools" / "webview2"

datas = [
    (str(HERE / "ui" / "splash.html"), "ui"),
    (str(HERE / "gui_backend.py"), "."),
    (str(HERE / "app.ico"), "."),
    (str(LIB / "Microsoft.Web.WebView2.Core.dll"), "webview2"),
    (str(LIB / "Microsoft.Web.WebView2.WinForms.dll"), "webview2"),
    (str(LIB / "runtimes" / "win-x64" / "native" / "WebView2Loader.dll"),
     "webview2/runtimes/win-x64/native"),
]

binaries = []
hiddenimports = ["clr", "ball_ui", "glass", "layered"]

for package in ("pythonnet", "clr_loader"):
    pkg_datas, pkg_binaries, pkg_hidden = collect_all(package)
    datas += pkg_datas
    binaries += pkg_binaries
    hiddenimports += pkg_hidden

a = Analysis(
    [str(HERE / "desktop_app.py")],
    pathex=[str(HERE)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["cv2", "fastapi", "uvicorn", "sklearn", "yaml", "starlette"],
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
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(HERE / "app.ico"),
    version=str(HERE / "build_tools" / "version_info.txt"),
)
