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


@case("free_letters() 只给单字母、不给已被占用的盘符")
def _free_letters() -> None:
    letters = ascii_tmp.free_letters()
    assert letters, "一个空闲盘符都没有？"
    for L in letters:
        assert len(L) == 1 and L.isalpha(), f"盘符形状不对：{L!r}"
        assert not os.path.exists(L + ":\\"), f"{L}: 其实已被占用"
    assert len(letters) == len(set(letters)), f"盘符重复：{letters}"


@case("_physical_dirs() 含程序目录旁边的可写落点、绝对且去重")
def _physical() -> None:
    dirs = ascii_tmp._physical_dirs()
    assert dirs, "_physical_dirs() 空了"
    assert all(d.is_absolute() for d in dirs), f"有相对路径：{dirs}"
    prog = ROOT
    want = {(prog / "临时" / "ascii").resolve(), (prog / "out" / "ascii_tmp").resolve()}
    got = {d.resolve() for d in dirs}
    assert want <= got, f"程序目录旁的落点不在候选里：缺 {want - got}"
    assert len({str(d).lower() for d in dirs}) == len(dirs), f"有重复：{dirs}"


@case("subst_tmpdir 认 DUALGUARD_ASCII_SUBST（不建盘符）")
def _subst_env() -> None:
    import tempfile
    old_hint, old_cache = ascii_tmp.SUBST_HINT, ascii_tmp._subst_cache
    with tempfile.TemporaryDirectory() as td:
        ascii_tmp.SUBST_HINT = Path(td) / "subst.txt"
        ascii_tmp._subst_cache = None
        old = os.environ.get("DUALGUARD_ASCII_SUBST")
        os.environ["DUALGUARD_ASCII_SUBST"] = td
        try:
            got = ascii_tmp.subst_tmpdir()
        finally:
            if old is None:
                os.environ.pop("DUALGUARD_ASCII_SUBST", None)
            else:
                os.environ["DUALGUARD_ASCII_SUBST"] = old
            ascii_tmp.SUBST_HINT, ascii_tmp._subst_cache = old_hint, old_cache
    assert got == Path(td), f"环境变量没被采纳：{got}"


@case("subst 真机一轮：建盘符 → 可写 → 撤销")
def _subst_live() -> None:
    if os.name != "nt":
        return
    letters = ascii_tmp.free_letters()
    if not letters:
        return                                        # 全占满，跳过（不算失败）
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        L = letters[0]
        target = Path(td)
        assert ascii_tmp._writable(target), f"目标目录不可写：{target}"
        ok = ascii_tmp.run_subst(L, target)
        root = Path(L + ":\\")
        try:
            assert ok, f"subst {L}: 失败"
            assert ascii_tmp.usable(root), f"{root} 不可用（ASCII 且能写）"
            got = ascii_tmp.mapping_of(L)
            assert got is not None, f"subst 表里查不到 {L}:"
            assert str(got).rstrip("\\").lower() == str(target).rstrip("\\").lower(), \
                f"{L}: 挂到了别处：{got}"
            probe = root / ".dg_probe_test"
            probe.write_bytes(b"ok")
            probe.unlink()
        finally:
            assert ascii_tmp.remove_subst(L), f"subst {L}: /D 失败"
        assert not root.exists(), f"撤销后 {root} 还在"
        assert ascii_tmp.mapping_of(L) is None, f"撤销后 subst 表里还有 {L}:"


@case("release_subst 只拆自己挂的那份（别人的盘符不碰）")
def _subst_foreign() -> None:
    if os.name != "nt":
        return
    letters = ascii_tmp.free_letters()
    if not letters:
        return                                        # 全占满，跳过
    import tempfile
    old_hint = ascii_tmp.SUBST_HINT
    with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as td2:
        L = letters[0]
        mine, other = Path(td), Path(td2)
        try:
            assert ascii_tmp.run_subst(L, other), f"subst {L}: 失败"
            # hint 写的是 mine，实际挂的是 other —— 模拟"同会话另一个进程占了同字母"
            ascii_tmp.SUBST_HINT = Path(td) / "subst.txt"
            ascii_tmp._subst_cache = None
            ascii_tmp.write_subst_hint(L, mine)
            ok = ascii_tmp.release_subst()
            assert ok is False, "目标不一致时应当保留盘符并返回 False"
            assert ascii_tmp.mapping_of(L) is not None, f"把别人挂的 {L}: 拆掉了"
            assert not ascii_tmp.SUBST_HINT.exists(), "hint 应当删掉（别让后面的人再信它）"
        finally:
            ascii_tmp.remove_subst(L)
            ascii_tmp.SUBST_HINT = old_hint
            ascii_tmp._subst_cache = None


@case("候选全空时 ascii_tmpdir() 走 subst 兜底")
def _subst_fallback() -> None:
    import tempfile
    old = (ascii_tmp.candidates, ascii_tmp.SUBST_HINT, ascii_tmp._cache,
           ascii_tmp._subst_cache, ascii_tmp.HINT)
    with tempfile.TemporaryDirectory() as td:
        ascii_tmp.candidates = lambda: []             # 标准目录全挂
        ascii_tmp._cache = None
        ascii_tmp._subst_cache = None
        ascii_tmp.SUBST_HINT = Path(td) / "subst.txt"
        ascii_tmp.HINT = Path(td) / "hint.txt"
        oldenv = os.environ.get("DUALGUARD_ASCII_SUBST")
        os.environ["DUALGUARD_ASCII_SUBST"] = td
        try:
            got = ascii_tmp.ascii_tmpdir()
        finally:
            (ascii_tmp.candidates, ascii_tmp.SUBST_HINT, ascii_tmp._cache,
             ascii_tmp._subst_cache, ascii_tmp.HINT) = old
            if oldenv is None:
                os.environ.pop("DUALGUARD_ASCII_SUBST", None)
            else:
                os.environ["DUALGUARD_ASCII_SUBST"] = oldenv
    assert got == Path(td), f"没走 subst 兜底：{got}"
    assert _is_ascii(got), f"兜底目录不是 ASCII：{got}"


@case("subst hint 写读一致、release_subst 不抛")
def _subst_hint() -> None:
    import tempfile
    old_hint, old_cache = ascii_tmp.SUBST_HINT, ascii_tmp._subst_cache
    with tempfile.TemporaryDirectory() as td:
        ascii_tmp.SUBST_HINT = Path(td) / "subst.txt"
        ascii_tmp._subst_cache = None
        try:
            ascii_tmp.write_subst_hint("Q", Path(td))
            rec = ascii_tmp.read_subst_hint()
            assert rec is not None and rec[0] == "Q", f"读回来不对：{rec}"
            assert str(rec[1]) == str(Path(td)), f"目标路径不对：{rec[1]}"
            ascii_tmp.SUBST_HINT.write_text("垃圾行", encoding="utf-8")
            assert ascii_tmp.read_subst_hint() is None, "垃圾行应当返回 None"
            ascii_tmp.release_subst()                  # 不应抛
            assert not ascii_tmp.SUBST_HINT.exists(), "hint 没被清掉"
        finally:
            ascii_tmp.SUBST_HINT, ascii_tmp._subst_cache = old_hint, old_cache


@case("只给相对路径时 subst 落盘/hint 都是绝对路径（换进程还能用）")
def _subst_absolute() -> None:
    if os.name != "nt" or not ascii_tmp.free_letters():
        return                                        # 非 Windows / 没空闲盘符，跳过
    import shutil
    rel = Path("out") / "_subst_rel_probe"            # 故意只给相对路径（同盘，relpath 才可用）
    old = (ascii_tmp.SUBST_HINT, ascii_tmp._subst_cache)
    old_phys = ascii_tmp._physical_dirs
    ascii_tmp.SUBST_HINT = ROOT / "out" / "_subst_rel_hint.txt"
    ascii_tmp._subst_cache = None
    ascii_tmp._physical_dirs = lambda: [rel]
    try:
        got = ascii_tmp.subst_tmpdir()
        rec = ascii_tmp.read_subst_hint()
    finally:
        ascii_tmp._physical_dirs = old_phys
        ascii_tmp.release_subst()                     # 先撤盘符（此时 SUBST_HINT 还指 probe 文件）
        ascii_tmp.SUBST_HINT, ascii_tmp._subst_cache = old
        shutil.rmtree(rel, ignore_errors=True)
    assert got is not None, "相对路径时没能建起 subst 盘符"
    assert rec is not None, "hint 没写出来"
    assert rec[1].is_absolute(), f"hint 里是相对路径：{rec[1]}"
    assert str(rec[1]) == str((ROOT / rel).resolve()), f"hint 目标不对：{rec[1]}"


def main() -> int:
    print(f"\n合计 {PASSED + len(FAILED)} 项：{PASSED} 通过 / {len(FAILED)} 失败")
    for f in FAILED:
        print("  -", f)
    return 0 if not FAILED else 1


if __name__ == "__main__":
    sys.exit(main())
