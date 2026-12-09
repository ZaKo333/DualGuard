# -*- mode: python ; coding: utf-8 -*-
"""ShenYingServer（服务端 + 网页前端）打包 spec。

产物：dist/ShenYingServer/ShenYingServer.exe（onedir，便于在 exe 同级塞外部模型）
用法（在 素材与源码 目录，用 shenying 环境）：
    python -m PyInstaller packaging/server.spec --noconfirm

打包策略：
  * 只读资源（网页、yunet.onnx、校准 json）→ 打进 _MEIPASS（sys._MEIPASS 下）。
  * 可编辑配置（configs/server.yaml、backend.bat、secrets.bat）→ 由 build_server.ps1
    拷到 exe 同级目录，便于改 token / 换后端而不必重新打包。
  * 1.16GB 的整脸生成模型 gend_feat.onnx + 判定头 face_gen_head.npz 是**外部运行时
    资源**，不打进 exe（generated_scorer 用 parents[4] 定位到 exe 同级）；缺了它
    整脸生成轴会按契约降级为 not_supported，不影响人脸/音频融合主链路。
"""
import sys
from pathlib import Path

ROOT = Path(SPECPATH).parent          # packaging/ -> 素材与源码
PROJ = ROOT.parent                    # 项目根（前端整合V3 在这）


def _collect(src: Path, dest: str) -> list[tuple[str, str]]:
    """把一个目录下所有文件按相对路径打成 (src, dest_dir) 元组，避免目录语义歧义。"""
    return [(str(p), str(Path(dest) / p.relative_to(src).parent))
            for p in sorted(src.rglob("*")) if p.is_file()]


datas = [
    # 2号 2026-12-08 20:35：不再把 前端整合V3\web、ui 打进服务端。
    # 理由：main.py 的静态托管要求 `not sys.frozen`（frozen 下 _SERVE_WEB 恒 False），
    # 打包进 _internal\web 的 1.9MB 页面永远走不到，还带着三个 _qa_before_*.html
    # 备份页——一旦有人从 8000 上翻出来就是"看错版本"。前端由 Electron 壳以 file:// 加载。
    (str(ROOT / "models" / "yunet.onnx"), "models"),
    (str(ROOT / "configs" / "genlike_baseline.json"), "configs"),
    (str(ROOT / "configs" / "spsl_baseline.json"), "configs"),
    # 2026-12-09 13:55：防骗知识库要进包。打包版 ROOT 是 exe 所在目录，
    # 而 data/kb.json 原先既没进包、路径也按 __file__ 算到 _internal 里，
    # 结果打包版 /api/kb 与 /api/qa/health 恒 0 卡（5号 12:33 报的"0 卡"就是这个）。
    # 文件只有 8KB，进 _internal\data\ 由 _kb_path() 的第二候选命中。
    (str(ROOT / "data" / "kb.json"), "data"),
]

a = Analysis(
    [str(ROOT / "run_server.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    # onnxruntime 在 generated_scorer / backends 里都是惰性 import，显式声明好让
    # PyInstaller 的 hook 把它的 DLL 一起带进来（YuNet 人脸检测也靠它）。
    hiddenimports=["onnxruntime"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # 服务端只用 numpy / cv2 / onnxruntime / fastapi，不碰 torch 那套重推理栈。
    # 这些是 onnxruntime.transformers 之类可选子模块（hook 会连带收集）引入的，
    # server/ 与 shared/ 源码里没有任何引用（grep 确认），排除后可把产物从数 GB
    # 压回几百 MB，也避免把 CUDA/torch 的 DLL 一起拖进来。
    excludes=[
        "torch", "torchvision", "torchaudio", "transformers",
        "sklearn", "scipy", "av", "pyarrow", "tensorflow",
        "onnxruntime.transformers",
    ],
    noarchive=False,
)

# ---- 修复 conda + PyInstaller 的 OpenSSL/依赖 DLL 错版问题 ----
# PyInstaller 的 bindepend 会按 Windows 搜索路径（如 Git\mingw64\bin）去找 _ssl.pyd
# 依赖的 libssl-3-x64.dll / libcrypto-3-x64.dll，收成一套更小的旧版，和 conda 的
# _ssl.pyd 不匹配，运行期直接 ImportError: DLL load failed while importing _ssl。
# 这里按 basename 强制覆盖为 conda Library\bin 的正版，并补齐 bindepend 没找到的
# libexpat.dll（pyexpat.pyd 的依赖，打包日志里唯一那条 "Library not found"）。
_LIB_BIN = Path(sys.prefix) / "Library" / "bin"
_conda_dlls = {p.name: str(p) for p in _LIB_BIN.glob("*.dll")}
# PyInstaller 6.x 的 TOC 是三元素元组 (dest_name, src_name, typecode)。
_fixed: dict[str, tuple] = {}
for _entry in a.binaries:
    _dest_name, _src_name, _typecode = _entry
    _key = Path(_dest_name).name
    if _key in _conda_dlls:
        _fixed[_key] = (_dest_name, _conda_dlls[_key], _typecode)
    else:
        _fixed[_key] = _entry
for _missing in ("libexpat.dll",):
    if _missing in _conda_dlls and _missing not in _fixed:
        _fixed[_missing] = (_missing, _conda_dlls[_missing], "BINARY")
a.binaries = list(_fixed.values())

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="ShenYingServer",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,          # 保留控制台：打日志、显示就绪 URL、Ctrl+C 停止
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="ShenYingServer",
)
