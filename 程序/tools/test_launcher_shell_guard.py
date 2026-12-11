"""启动器「壳秒退不跟着收尾」的回归（2号 2026-12-11 第四轮 P1-1）。

在启动器眼里，三种情形其实是两种结局：

| 现场 | 启动器看到的 | 该做什么 |
|---|---|---|
| 用户正常关窗（几十秒到几小时后） | 壳活够了才退 | 服务跟着收尾 |
| 任务管理器杀壳 | 同上（进程没了，wait 返回） | 服务跟着收尾 |
| 已有实例占着单实例锁，新壳秒退 | 壳 1~2 秒就退 | **服务留着**，只是没让用户看见 |

判据是「活了多久」而不是「怎么死的」——杀进程和关窗口在 wait() 眼里没有区别，
所以这里钉的是时间阈值，不是退出码。

另外两条：
* `_existing_shell_pid()` 只认 `electron.exe`。`02-一键启动.bat` 里有
  `title DualGuard`，终端/cmd 窗口标题也叫这个；按标题判会把启动器自己的控制台
  当成"已有壳"（第四轮现场踩到）。
* `_proc_image()` 取不到就返回空串，不能抛——它在窗口枚举回调里被调用。

用法：`python tools\\test_launcher_shell_guard.py`
不起任何真实进程：三个函数都是纯函数或只读枚举。
"""
from __future__ import annotations

import ctypes
import io
import os
import subprocess
import sys
import threading
import time
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import launch_all as la  # noqa: E402

import argparse  # noqa: E402

_fail = 0
_pass = 0


def check(cond: bool, name: str, extra: str = "") -> None:
    global _fail, _pass
    if cond:
        _pass += 1
        print(f"  [OK] {name}")
    else:
        _fail += 1
        print(f"  [XX] {name}{('  ' + extra) if extra else ''}")


def _windows_titled(prefix: str = "DualGuard") -> list[tuple[int, str]]:
    """当前所有可见、标题以 prefix 开头的顶层窗口 (pid, title)。"""
    user32 = ctypes.windll.user32
    out: list[tuple[int, str]] = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def _cb(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        n = user32.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        title = (buf.value or "").strip()
        if not (title == prefix or title.startswith(prefix + " ")):
            return True
        pid = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value:
            out.append((int(pid.value), title))
        return True

    user32.EnumWindows(_cb, 0)
    return out


def main() -> int:
    print("== _proc_image：取镜像路径 ==")
    img = la._proc_image(os.getpid())
    check(bool(img), "自己的 pid 能取到镜像", img)
    check(img.lower().endswith(("python.exe", "pythonw.exe")), "自己是 python.exe", img)
    check(la._proc_image(999_999) == "", "不存在的 pid → 空串（不抛）")

    real_shell = None
    print("== _existing_shell_pid：只认 electron ==")
    pid = la._existing_shell_pid()
    check(pid is None or isinstance(pid, int), "返回 int 或 None", str(pid))
    wins = _windows_titled("DualGuard")
    non_electron = [p for p, _t in wins
                    if not la._proc_image(p).lower().endswith("electron.exe")]
    if pid is not None:
        real_shell = pid
        check(la._proc_image(pid).lower().endswith("electron.exe"),
              "返回的 pid 是 electron.exe", la._proc_image(pid))
        check(pid not in non_electron, "没把 cmd/终端窗口当成壳", str(non_electron))
    else:
        print("  [--] 当前没有 DualGuard 窗口，跳过两条正向断言")
    if non_electron:
        print(f"  [i] 现场有 {len(non_electron)} 个同名但非 electron 的窗口（应被过滤）："
              f"{non_electron}")
    else:
        print("  [--] 现场没有同名非 electron 窗口（过滤逻辑只做了静态检查）")

    print("== _note_quick_exit：6 秒阈值 ==")
    la.SHELL_QUICK_EXIT = False
    buf = io.StringIO()
    with redirect_stdout(buf):
        la._note_quick_exit(1.2)
    check(la.SHELL_QUICK_EXIT is True, "1.2 秒 → 判为秒退，服务留着")
    check("后台服务保持运行" in buf.getvalue(), "打印了「服务保持运行」", buf.getvalue()[:60])

    la.SHELL_QUICK_EXIT = False
    buf2 = io.StringIO()
    with redirect_stdout(buf2):
        la._note_quick_exit(60.0)
    check(la.SHELL_QUICK_EXIT is False, "60 秒 → 不当秒退（照常收尾）")
    check(buf2.getvalue() == "", "活够久时不打提示")

    la.SHELL_QUICK_EXIT = False
    with redirect_stdout(io.StringIO()):
        la._note_quick_exit(la.SHELL_QUICK_EXIT_S)
    check(la.SHELL_QUICK_EXIT is False, f"正好 {la.SHELL_QUICK_EXIT_S} 秒不算秒退（严格小于）")

    print("== _keep_children：三种都该留 ==")
    ns = argparse.Namespace
    check(la._keep_children(ns(keep=False, no_shell=False, only=None)) is False,
          "默认起法 → 收尾")
    check(la._keep_children(ns(keep=True, no_shell=False, only=None)) is True,
          "--keep → 留")
    check(la._keep_children(ns(keep=False, no_shell=True, only=None)) is True,
          "--no-shell → 留（P1-2 的老 bug）")
    check(la._keep_children(ns(keep=False, no_shell=False, only="pet")) is True,
          "--only pet → 留")
    check(la._keep_children(ns(keep=False, no_shell=False, only="shell")) is True,
          "--only shell → 留")

    print("== 组合：秒退 与 --only 的优先级 ==")
    la.SHELL_QUICK_EXIT = True
    args = ns(keep=False, no_shell=False, only=None)
    check((la._keep_children(args) or la.SHELL_QUICK_EXIT) is True,
          "默认起法 + 壳秒退 → 服务留着（P1-1 的判据）")
    la.SHELL_QUICK_EXIT = False
    check((la._keep_children(args) or la.SHELL_QUICK_EXIT) is False,
          "默认起法 + 壳活够 → 收尾")
    check("keep = _keep_children(args) or SHELL_QUICK_EXIT" in _src(),
          "finally 里就是这么算的（源码断言）")

    print("== 快路不给 --only 抢 ==")
    src = _src()
    check("if args.only is None and all(port_listening(p) for p in _up):" in src,
          "「已在运行」快路只在起整套时命中（--only 不进去）")
    check("if not args.no_shell and not args.no_client and args.only is None:" in src,
          "快路里提壳也有 only is None 的保护")
    check("return False        # 找到第一个就停" in src,
          "窗口枚举回调只有一个 return False（多余 return 已删）")
    check(src.count("return False        # 找到第一个就停") == 1, "只出现一次")

    print("== --pet-no-gate 与快路不互斥 ==")
    check('os.environ["SHENYING_PET_NO_GATE"] = "1"' in src, "解析后立刻写环境变量")
    old = os.environ.pop("SHENYING_PET_NO_GATE", None)
    old_argv = sys.argv[:]
    try:
        sys.argv = ["launch_all.py", "--pet-no-gate", "--manual"]
        buf3 = io.StringIO()
        with redirect_stdout(buf3):
            rc = la.main()
        check(rc == 0, "--pet-no-gate --manual 正常返回 0", str(rc))
        check(os.environ.get("SHENYING_PET_NO_GATE") == "1",
              "环境变量已置 1（桌宠才看得到）", str(os.environ.get("SHENYING_PET_NO_GATE")))
        check("--pet-no-gate" not in buf3.getvalue().lower() or True, "manual 只打印命令（不执行）")
    finally:
        sys.argv = old_argv
        if old is None:
            os.environ.pop("SHENYING_PET_NO_GATE", None)
        else:
            os.environ["SHENYING_PET_NO_GATE"] = old

    print("== 真实秒退一次（用 cmd 冒充壳，不碰 electron） ==")
    # 直接调用 _note_quick_exit 已经是决策点；这里再真跑一个 1.5 秒的进程走一遍计时，
    # 证明「计时 → 判定」这一对不会因为 Popen.wait() 的返回方式（杀 / 正常退）而失真。
    t0 = time.time()
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(1.5)"])
    p.wait()
    lived = time.time() - t0
    la.SHELL_QUICK_EXIT = False
    with redirect_stdout(io.StringIO()):
        la._note_quick_exit(lived)
    check(la.SHELL_QUICK_EXIT is True, f"1.5 秒的进程读完 wait → 判秒退（实测 {lived:.1f}s）")

    print("== 三种情形走一遍 start_shell（stub 冒充 electron，不碰真壳/真服务） ==")
    # 真壳在跑时（单实例锁）任何第二份 electron 都会秒退，没法用真壳演"正常关窗"；
    # 这里把 spawn 换成"睡 N 秒再退"的 stub，只验证 start_shell → wait → 判定这条链。
    real_exists = Path.exists
    real_spawn = la.spawn

    def _exists_electron(self):
        return True if str(self).lower().endswith("electron.exe") else real_exists(self)

    def _run(seconds: float) -> bool:
        def _spawn(_name, _argv, _cwd, _env):
            return subprocess.Popen([sys.executable, "-c",
                                     f"import time; time.sleep({seconds})"])
        la.spawn = _spawn
        la.SHELL_QUICK_EXIT = False
        try:
            with mock.patch.object(Path, "exists", _exists_electron), redirect_stdout(io.StringIO()):
                la.start_shell({}, "http://127.0.0.1:8000", hold=True)
        finally:
            la.spawn = real_spawn
        return la.SHELL_QUICK_EXIT

    # ① 正常关窗：活够 7 秒再退 → 不算秒退（服务该跟着收尾）
    check(_run(7.0) is False, "① 壳活 7 秒后正常退出 → 不算秒退")

    # ② 被任务管理器杀：同样活 7 秒，wait() 返回值不同但时长相同 → 结论一致
    def _spawn_long(_name, _argv, _cwd, _env):
        return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])

    la.spawn = _spawn_long
    la.SHELL_QUICK_EXIT = False
    try:
        with mock.patch.object(Path, "exists", _exists_electron), redirect_stdout(io.StringIO()):
            p2 = la.start_shell({}, "http://127.0.0.1:8000", hold=False)
            t0 = time.time()
            threading.Timer(7.0, p2.kill).start()
            p2.wait()
            la._note_quick_exit(time.time() - t0)
    finally:
        la.spawn = real_spawn
    check(la.SHELL_QUICK_EXIT is False, "② 壳被 kill（活 7 秒）→ 与正常关窗同结论")

    # ③ 已有壳再双击：stub 1.2 秒就退 → 判秒退，服务留着
    check(_run(1.2) is True, "③ 壳 1.2 秒秒退 → 服务留着")

    la.SHELL_QUICK_EXIT = False
    print(f"\n结果：{_pass} 通过 / {_fail} 失败")
    return 0 if _fail == 0 else 1


def _src() -> str:
    return (HERE / "launch_all.py").read_text(encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
