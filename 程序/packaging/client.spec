# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置 —— 客户端 ShenYingGuard.exe

设计约束（方案文档 v0.2）：
- 客户端不打包任何 ML 框架，torch/onnxruntime 只在服务端；
  这里唯一带原生依赖的是 windows-capture（Rust 写的 .pyd）和 opencv。
- onedir 而不是 onefile：onefile 每次启动要解压约 200MB 到临时目录，
  冷启动 5~8 秒，用户会以为程序卡死。onedir 首启 1 秒内。
- PySide6 要显式排除大件（QtWebEngine / 3D / 多媒体），否则包体翻倍。
"""

import os
import sys

from PyInstaller.utils.hooks import collect_submodules

block_cipher = None

# spec 里的相对路径按 spec 所在目录解析，统一转绝对路径，
# 否则从源码根目录调用时会去找 packaging/client/ui.py
BASE = os.path.abspath(os.path.join(SPECPATH, ".."))

# 先看 PyInstaller 自己能不能找到 libssl/libcrypto（Python 3.11 起通常从
# python311.dll 同目录带过来），找不到再从 conda 的 Library\bin 补。
# 缺了它们的表现是：打包后一连接就 ImportError: DLL load failed while importing _ssl。
_ENV_ROOT = os.path.dirname(os.path.abspath(sys.executable))
_SSL_DLLS = []
for _name in ("libssl-3-x64.dll", "libcrypto-3-x64.dll"):
    _p = os.path.join(_ENV_ROOT, "Library", "bin", _name)
    if os.path.exists(_p):
        _SSL_DLLS.append((_p, "."))
    else:
        print(f"[spec] Library\\bin 里没有 {_name}，交给 PyInstaller 的 ssl hook")

hidden = [
    "windows_capture",       # .pyd 原生扩展，静态分析发现不了
    "soundcard",
    "cffi",
    "_cffi_backend",
    "client.pipeline",
    "client.capture",
    "client.grade",          # 抓帧线程里判"糊不糊"，决定要不要锐化
    "client.wsclient",
    "shared.config",
    "shared.protocol",
    "shared.audio_devices",
    "shared.imgio",
    "tools.probe_windows",   # 界面枚举窗口要用
] + collect_submodules("websockets")

excludes = [
    "torch", "torchvision", "onnxruntime", "scipy", "sklearn",
    "matplotlib", "pandas", "IPython", "notebook",
    "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtWebEngineQuick",
    "PySide6.Qt3DCore", "PySide6.Qt3DRender", "PySide6.Qt3DInput", "PySide6.Qt3DLogic",
    "PySide6.Qt3DAnimation", "PySide6.Qt3DExtras",
    "PySide6.QtMultimedia", "PySide6.QtMultimediaWidgets",
    "PySide6.QtQuick", "PySide6.QtQml", "PySide6.QtQuick3D",
    "PySide6.QtCharts", "PySide6.QtDataVisualization", "PySide6.QtPdf",
    "PySide6.QtSql", "PySide6.QtTest", "PySide6.QtOpenGL", "PySide6.QtOpenGLWidgets",
]

a = Analysis(
    [os.path.join(BASE, "client", "ui.py")],
    pathex=[BASE],
    binaries=_SSL_DLLS,
    datas=[
        (os.path.join(BASE, "configs", "client.yaml"), "configs"),
        # YuNet 人脸检测模型（232KB）：自动 ROI 挑"哪一格有脸"要用它。
        # 放 _internal/models/ 下，client/facedet.py 会顺着 sys._MEIPASS 找到。
        (os.path.join(BASE, "models", "yunet.onnx"), "models"),
    ],
    hiddenimports=hidden,
    hookspath=[],
    runtime_hooks=[],
    excludes=excludes,
    cipher=block_cipher,
    noarchive=False,
)

# 裁掉用不上的大件：
# - cv2 自带 39MB 的 ffmpeg 后端（只做 imencode/缩放，不读写视频文件）
# - Qt 的 99 个翻译文件（只有中文界面）
# - opengl32sw.dll 20MB（软件 OpenGL 回退，只有远程桌面/无显卡环境才用）
# - QtQuick/Qml/Pdf（我们只用 Widgets）
_DROP_BIN = (
    "opencv_videoio_ffmpeg",
    "opengl32sw",
    "qt6quick",
    "qt6qml",
    "qt6pdf",
    "qdirect2d",
)
a.binaries = [b for b in a.binaries
              if not any(k in os.path.basename(b[0]).lower() for k in _DROP_BIN)]
a.datas = [d for d in a.datas
           if "translations" not in d[0].replace("\\", "/").split("/")
           and not any(k in os.path.basename(d[0]).lower() for k in _DROP_BIN)]
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="ShenYingGuard",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,               # UPX 会招杀软误报，不划算
    console=False,           # GUI 程序不弹黑框
    icon=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    name="ShenYingGuard",
)
