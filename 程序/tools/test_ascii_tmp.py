"""ASCII 临时目录兜底（`shared/ascii_tmp.py` + `server/core/facecrop._ascii_path`）。

背景（2号 12-12 点名要这个测试）：OpenCV 读 ONNX 走窄字符 `fopen`，路径带中文就
`Can't read ONNX file`，而 `tempfile.gettempdir()` 在"中文用户名 / TEMP 不可写"两种
情况下会静默把副本也落到中文路径 —— 上层只看得到"检不到脸"，不知道是模型根本没读进来。

这里钉住四件事：
1. `candidates()` 里出现的都是绝对路径，且 `DUALGUARD_ASCII_TMP` 排在最前；
2. `ascii_copy()` 把中文名文件复制到纯 ASCII 路径、大小一致，第二次调用命中缓存；
3. `facecrop._ascii_path()` 对本来就 ASCII 的路径**原样返回**，不为它多做一次拷贝；
4. 候选目录全都不可用时，`_ascii_path()` 退回原路径（宁可用它试一次，也不要抛异常）。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from shared import ascii_tmp  # noqa: E402
from server.core import facecrop  # noqa: E402

FAILED: list[str] = []
PASSED = 0


def case(name):
    def deco(fn):
        global PASSED
        try:
            fn()
        except AssertionError as exc:
            FAILED.append(f"{name}：{exc}")
            print(f"[FAIL] {name}：{exc}")
        except Exception as exc:                      # noqa: BLE001
            FAILED.append(f"{name}：{type(exc).__name__} {exc}")
            print(f"[FAIL] {name}：{type(exc).__name__} {exc}")
        else:
            PASSED += 1
            print(f"[ok] {name}")
        return fn
    return deco


def _is_ascii(p: Path) -> bool:
    try:
        str(p).encode("ascii")
        return True
    except UnicodeEncodeError:
        return False


@case("candidates() 全是绝对路径，且环境变量优先")
def _cand() -> None:
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        marker = Path(td) / "ascii-probe"
        old = os.environ.get("DUALGUARD_ASCII_TMP")
        os.environ["DUALGUARD_ASCII_TMP"] = str(marker)
        try:
            cands = ascii_tmp.candidates()
        finally:
            if old is None:
                os.environ.pop("DUALGUARD_ASCII_TMP", None)
            else:
                os.environ["DUALGUARD_ASCII_TMP"] = old
    assert cands, "candidates() 空了"
    assert all(c.is_absolute() for c in cands), f"有相对路径：{cands}"
    assert cands[0] == marker, f"环境变量没排在最前：{cands[0]}"


@case("ascii_copy 复制到纯 ASCII 路径、大小一致、第二次命中缓存")
def _copy() -> None:
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "鉴真模型_云台.onnx"
        payload = b"ONNX" + b"\x00" * 4096
        src.write_bytes(payload)
        dst = ascii_tmp.ascii_copy(src, "dgtest")
        assert dst.is_file(), f"副本不存在：{dst}"
        assert _is_ascii(dst), f"副本路径仍含非 ASCII：{dst}"
        assert dst.stat().st_size == len(payload), \
            f"大小不一致：{dst.stat().st_size} vs {len(payload)}"
        mtime = dst.stat().st_mtime_ns
        again = ascii_tmp.ascii_copy(src, "dgtest")
        assert again == dst, f"第二次返回了别的路径：{again} != {dst}"
        assert again.stat().st_mtime_ns == mtime, "第二次又复制了一遍（缓存没命中）"


@case("facecrop._ascii_path 对 ASCII 路径原样返回")
def _ascii_passthrough() -> None:
    p = Path("C:/Windows/System32/yunet.onnx") if os.name == "nt" else Path("/tmp/yunet.onnx")
    got = facecrop._ascii_path(p)
    assert got == p, f"ASCII 路径被改成了 {got}"


@case("facecrop._ascii_path 对中文路径给回 ASCII 可读路径")
def _ascii_convert() -> None:
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "中文目录" / "yunet.onnx"
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_bytes(b"ONNX" + b"\x00" * 2048)
        got = facecrop._ascii_path(src)
        assert got.is_file(), f"返回的路径不存在：{got}"
        assert _is_ascii(got), f"返回的路径仍含非 ASCII：{got}"
        assert got.stat().st_size == src.stat().st_size, "副本大小不一致"


@case("候选目录全不可用时退回原路径，不抛异常")
def _fallback() -> None:
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "中文" / "yunet.onnx"
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_bytes(b"ONNX" + b"\x00" * 1024)
        old_pick = ascii_tmp.ascii_tmpdir
        ascii_tmp.ascii_tmpdir = lambda: None            # 模拟"一个可用目录都没有"
        try:
            got = facecrop._ascii_path(src)
        finally:
            ascii_tmp.ascii_tmpdir = old_pick
        assert got == src, f"没有可用目录时应当退回原路径，实际 {got}"


@case("hint 文件写读一致")
def _hint() -> None:
    import tempfile
    old = ascii_tmp.HINT
    with tempfile.TemporaryDirectory() as td:
        ascii_tmp.HINT = Path(td) / "hint.txt"
        try:
            ascii_tmp.write_hint(Path(td))
            assert ascii_tmp.read_hint() == Path(td), "hint 读回来不一样"
        finally:
            ascii_tmp.HINT = old


def main() -> int:
    print(f"\n合计 {PASSED + len(FAILED)} 项：{PASSED} 通过 / {len(FAILED)} 失败")
    for f in FAILED:
        print("  -", f)
    return 0 if not FAILED else 1


if __name__ == "__main__":
    sys.exit(main())
