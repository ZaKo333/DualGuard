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

最后一道兜底（2026-12-13，第七轮三方测试 P0-1）
---------------------------------------------
上面六个全部 PermissionError 时（DSH 会话的子进程、受限账户、只读盘），
用 `subst` 把**程序目录旁边**一个能写的中文路径挂成 ASCII 盘符（`X:\\`），
再拿那个盘符当临时目录。`subst` 是 per-session 的：同一登录会话里所有进程
都能看到，所以服务、启动器、单测共用同一个 `X:\\` 不会打架。

- 环境变量 `DUALGUARD_ASCII_SUBST` 可直接指定盘符根（`X:\\`）；
- 建过的盘符记在 `程序/out/ascii_tmp_subst.txt`（一行 `X:<TAB>物理路径`），
  后面的进程先复用它，不重复 `subst`；
- `release_subst()` 供测试/卸载脚本撤销本模块建的盘符。

hint 文件是给"没有经过启动器"的进程用的：单测、诊断脚本直接 `python x.py` 跑，
拿不到启动器设的环境变量，读一眼 hint 就能和服务进程用同一份目录，
不会出现"服务里有人脸、单测里 YuNet 不可用"的割裂。
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from pathlib import Path

# 程序\out\ascii_tmp_hint.txt —— 启动器挑好目录后写一行路径
HINT = Path(__file__).resolve().parents[1] / "out" / "ascii_tmp_hint.txt"
# 程序\out\ascii_tmp_subst.txt —— 本模块建过的 subst 盘符（一行：X:<TAB>物理路径）
SUBST_HINT = Path(__file__).resolve().parents[1] / "out" / "ascii_tmp_subst.txt"
# 挑盘符的顺序：从后往前，避开 A/B（软驱）、C/D（系统与数据盘）
SUBST_LETTERS = "XYZWVUTSRQP"
_CREATE_NO_WINDOW = 0x08000000

_cache: "Path | None" = None
_subst_cache: "Path | None" = None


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


def _writable(d: Path) -> bool:
    """能不能真写进去（**不要求 ASCII**：subst 之后的盘符才是 ASCII 的）。"""
    try:
        d.mkdir(parents=True, exist_ok=True)
        probe = d / (".dg_probe_%d" % os.getpid())
        probe.write_bytes(b"ok")
        probe.unlink()
        return True
    except OSError:
        return False


def free_letters() -> "list[str]":
    """当前没被占用的盘符候选（`X:` 到 `Q:`）。"""
    out: "list[str]" = []
    for letter in SUBST_LETTERS:
        try:
            if not os.path.exists(letter + ":\\"):
                out.append(letter)
        except OSError:
            continue
    return out


def run_subst(letter: str, target: Path) -> bool:
    """把这个盘符挂到 target（失败返回 False，不抛）。"""
    if os.name != "nt":
        return False
    try:
        cp = subprocess.run(["subst", letter + ":", str(target)],
                            capture_output=True, timeout=10,
                            creationflags=_CREATE_NO_WINDOW)
        return cp.returncode == 0
    except Exception:  # noqa: BLE001 —— subst 缺失、超时、权限，统一当"没成"
        return False


def mapping_of(letter: str) -> "Path | None":
    """这个盘符现在挂到哪（不是 subst 出来的、或没挂，返回 None）。

    `subst` 不带参数会打出 `X:\\: => D:\\dir` 这样的表，解析它才能判断
    "这个盘符是不是我挂的"——同会话里别的进程可能用同一个字母。
    """
    if os.name != "nt":
        return None
    try:
        cp = subprocess.run(["subst"], capture_output=True, text=True, timeout=10,
                            encoding="mbcs", errors="replace",
                            creationflags=_CREATE_NO_WINDOW)
    except Exception:  # noqa: BLE001
        return None
    want = letter.strip().rstrip(":\\").upper()
    for line in (cp.stdout or "").splitlines():
        head, sep, tail = line.partition("=>")
        if not sep:
            continue
        # 表里的形状是 `X:\: => D:\dir`，冒号后面还跟一个反斜杠，别按最后一个字符剥
        h = head.strip()
        if len(h) < 2 or h[1] != ":":
            continue
        if h[0].upper() != want:
            continue
        tgt = tail.strip()
        return Path(tgt) if tgt else None
    return None


def remove_subst(letter: str) -> bool:
    """撤销盘符（只对 subst 出来的盘符有效，删不到真盘）。"""
    if os.name != "nt":
        return False
    try:
        cp = subprocess.run(["subst", letter + ":", "/D"],
                            capture_output=True, timeout=10,
                            creationflags=_CREATE_NO_WINDOW)
        return cp.returncode == 0
    except Exception:  # noqa: BLE001
        return False


def write_subst_hint(letter: str, target: Path) -> None:
    try:
        SUBST_HINT.parent.mkdir(parents=True, exist_ok=True)
        SUBST_HINT.write_text("%s\t%s" % (letter, target), encoding="utf-8")
    except OSError:
        pass


def read_subst_hint() -> "tuple[str, Path] | None":
    try:
        if not SUBST_HINT.is_file():
            return None
        line = SUBST_HINT.read_text(encoding="utf-8", errors="replace").strip()
        if not line:
            return None
        letter, _, target = line.partition("\t")
        letter = letter.strip().rstrip(":\\").upper()
        if len(letter) != 1 or not target.strip():
            return None
        return letter, Path(target.strip())
    except OSError:
        return None


def _physical_dirs() -> "list[Path]":
    """能写就行（不要求 ASCII）的物理目录，给 subst 当挂载目标。

    先试标准候选，再试程序目录旁边——第七轮那份报告里恰恰是标准目录全挂、
    程序目录能写，所以这两条必须有。
    """
    out = list(candidates())
    prog = Path(__file__).resolve().parents[1]
    out.append(prog / "临时" / "ascii")
    out.append(prog / "out" / "ascii_tmp")
    seen = set()
    uniq: "list[Path]" = []
    for d in out:
        k = str(d).lower()
        if k not in seen:
            seen.add(k)
            uniq.append(d)
    return uniq


def subst_tmpdir() -> "Path | None":
    """最后手段：用 subst 造一个 ASCII 盘符根，返回 `X:\\`；做不到返回 None。"""
    global _subst_cache
    if _subst_cache is not None and usable(_subst_cache):
        return _subst_cache
    if os.name != "nt":
        return None
    env = (os.environ.get("DUALGUARD_ASCII_SUBST") or "").strip()
    if env:
        p = Path(env)
        if usable(p):
            _subst_cache = p
            return p
    rec = read_subst_hint()
    if rec is not None:
        letter, _target = rec
        p = Path(letter + ":\\")
        if usable(p):
            _subst_cache = p
            write_hint(p)
            return p
    target = None
    for d in _physical_dirs():
        if _writable(d):
            # 必须落成绝对路径：subst 是 per-session 的、hint 要给**别的进程**读，
            # 记相对路径的话换个 cwd 就指到别处去了（自测时踩到过一次）。
            target = Path(d).resolve()
            break
    if target is None:
        return None
    for letter in free_letters():
        if not run_subst(letter, target):
            continue
        p = Path(letter + ":\\")
        if usable(p):
            _subst_cache = p
            write_subst_hint(letter, target)
            write_hint(p)
            return p
        remove_subst(letter)
    return None


def release_subst() -> bool:
    """撤销**本模块挂的那一份**盘符（测试与卸载用；没有记录就什么都不做）。

    只按 hint 里的（字母, 目标）去拆，并且先 `mapping_of()` 对一下目标：同会话里
    另一个进程可能用同一个字母挂了别的目录，盲拆会把别人的目录掀掉。
    目标不一致时保留盘符、返回 False（hint 照样删掉，别让后面的人再信它）。
    """
    global _subst_cache
    rec = read_subst_hint()
    ok = True
    if rec is not None:
        letter, target = rec
        cur = mapping_of(letter)
        if cur is None:
            ok = True                                  # 已经不在了，没什么可拆
        elif str(cur).rstrip("\\").lower() == str(target).rstrip("\\").lower():
            ok = remove_subst(letter)
        else:
            ok = False                                 # 别人挂的，不碰
    try:
        SUBST_HINT.unlink()
    except OSError:
        pass
    _subst_cache = None
    return ok


def ascii_tmpdir() -> "Path | None":
    """返回第一个可用的 ASCII 可写目录；一个都没有时返回 None（调用方要打 WARN）。"""
    global _cache
    if _cache is not None and usable(_cache):
        return _cache
    for d in candidates():
        if usable(d):
            _cache = d
            return d
    d = subst_tmpdir()
    if d is not None:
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
