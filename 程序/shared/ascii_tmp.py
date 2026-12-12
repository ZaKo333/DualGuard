"""ASCII 且**可写**的临时目录 —— OpenCV 读 ONNX 只认窄字符路径，专治"静默降级"。

为什么不能直接用 `tempfile.gettempdir()`
----------------------------------------
OpenCV 的 DNN/ONNX 解析器在 Windows 上走窄字符 `fopen`，路径里带中文就读不了：

    cv2.error: Can't read ONNX file: D:\\...\\鉴真模型\\...\\yunet.onnx

以前的绕法是"把模型复制到 TEMP 再用"，但 `tempfile.gettempdir()` 有两个洞：

1. **用户名带中文**：`C:\\Users\\张三\\AppData\\Local\\Temp` 复制过去还是中文；
2. **TEMP 不可写**（受限账户、沙箱、只读盘）：`tempfile` 会静默退回当前工作目录，
   而产品目录叫 `…\\DualGuard\\程序`，副本又落回中文路径。

两种情况都不报错，上层看到的只是"检测器变成 none / 一直没脸"，于是出现
"体检全绿、功能不工作"。这里改成：候选目录逐个**真写一个探针文件**验证，
并且要求路径纯 ASCII 才认。

候选顺序（第一个可用的胜出）
--------------------------
`DUALGUARD_ASCII_TMP` → 启动器留下的 hint 文件 → TEMP/TMP → `%LOCALAPPDATA%\\Temp`
→ `%PUBLIC%\\DualGuard\\tmp` → `%ProgramData%\\DualGuard\\tmp` → `%SystemRoot%\\Temp`

hint 文件是给"没有经过启动器"的进程用的：单测、诊断脚本直接 `python x.py` 跑，
拿不到启动器设的环境变量，读一眼 hint 就能和服务进程用同一份目录，
不会出现"服务里有人脸、单测里 YuNet 不可用"的割裂。
"""

from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path

# 程序\out\ascii_tmp_hint.txt —— 启动器挑好目录后写一行路径
HINT = Path(__file__).resolve().parents[1] / "out" / "ascii_tmp_hint.txt"

_cache: "Path | None" = None


def candidates() -> "list[Path]":
    """按优先级列出候选目录（未验证）。"""
    out: "list[Path]" = []
    env = (os.environ.get("DUALGUARD_ASCII_TMP") or "").strip()
    if env:
        out.append(Path(env))
    hint = read_hint()
    if hint is not None:
        out.append(hint)
    for key in ("TEMP", "TMP"):
        v = (os.environ.get(key) or "").strip()
        if v:
            out.append(Path(v))
    local = (os.environ.get("LOCALAPPDATA") or "").strip()
    if local:
        out.append(Path(local) / "Temp")
    public = (os.environ.get("PUBLIC") or "").strip()
    if public:
        out.append(Path(public) / "DualGuard" / "tmp")
    common = (os.environ.get("ProgramData") or "").strip()
    if common:
        out.append(Path(common) / "DualGuard" / "tmp")
    win = (os.environ.get("SystemRoot") or "").strip()
    if win:
        out.append(Path(win) / "Temp")
    seen = set()
    uniq: "list[Path]" = []
    for d in out:
        k = str(d).lower()
        if k not in seen:
            seen.add(k)
            uniq.append(d)
    return uniq


def usable(d: Path) -> bool:
    """这个目录能不能用：路径纯 ASCII、能建目录、能真写进去一个字节。"""
    try:
        if not str(d).isascii():
            return False
        d.mkdir(parents=True, exist_ok=True)
        probe = d / (".dg_probe_%d" % os.getpid())
        probe.write_bytes(b"ok")
        probe.unlink()
        return True
    except OSError:
        return False


def ascii_tmpdir() -> "Path | None":
    """返回第一个可用的 ASCII 可写目录；一个都没有时返回 None（调用方要打 WARN）。"""
    global _cache
    if _cache is not None and usable(_cache):
        return _cache
    for d in candidates():
        if usable(d):
            _cache = d
            return d
    _cache = None
    return None


def ascii_copy(src: Path, prefix: str = "dg") -> Path:
    """把 src 复制到 ASCII 临时目录并返回副本路径。

    源路径本来就是 ASCII、或用不了 ASCII 目录时，原样返回 src
    （OpenCV 对纯 ASCII 路径没问题；用不了目录只能退回原路径，让上层去报降级）。
    """
    src = Path(src)
    try:
        if str(src).isascii():
            return src
        if not src.is_file():
            return src
    except OSError:
        return src
    dst_dir = ascii_tmpdir()
    if dst_dir is None:
        return src
    tag = hashlib.md5(str(src).encode("utf-8")).hexdigest()[:10]
    dst = dst_dir / ("%s_%s%s" % (prefix, tag, src.suffix))
    try:
        if (not dst.is_file()) or dst.stat().st_size != src.stat().st_size:
            shutil.copyfile(src, dst)
        return dst
    except OSError:
        return src


def write_hint(d: Path) -> None:
    """把挑好的目录记下来，给不经启动器的进程（单测/诊断脚本）用。"""
    try:
        HINT.parent.mkdir(parents=True, exist_ok=True)
        HINT.write_text(str(d), encoding="utf-8")
    except OSError:
        pass


def read_hint() -> "Path | None":
    try:
        if not HINT.is_file():
            return None
        t = HINT.read_text(encoding="utf-8", errors="replace").strip()
        return Path(t) if t else None
    except OSError:
        return None
