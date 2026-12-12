"""`start_guarded()` 的桌宠门控分支（2号 2026-12-11 20:35 派活）。

为什么单独测这一段：桌宠是"无端口"进程，重复起第二份不会报错，只会在回环上互抢；
而 `--pet-no-gate` 是演示幕 5A 的命门 —— 旧 pet 带门控在跑时，新启动器必须把它换成
不门控的那份，否则 `/api/pet/state` 一直是 `gate=not_in_meeting`，等多久都不出声。

判据是**命令行里的 `--no-meeting-gate`**，不是退出码。四种情形：

| 情形 | 期望 |
|---|---|
| 旧 pet 带 `--no-meeting-gate`，这次也要 no-gate | `[skip]`，不动 |
| 旧 pet 不带，这次要 no-gate | `[fix]`：taskkill 旧 pid → 起新的 |
| 旧 pet 带，这次不带（默认带门控） | `[fix]`：同上（判据对称） |
| `cmdline_of()` 返回空串（权限受限查不到） | `[fix]`：宁可多起一次，也不能静默留着 |

最后那条是 2号 20:35 改的行（`if not cmd or has != want`），必须有用例守着。
另外钉住：非 pet 进程照旧只判存活（不查命令行、不受 `SHENYING_PET_NO_GATE` 影响）。

用法：`python tools\\test_pet_gate_swap.py`（纯 mock，不起任何真实进程）
"""
from __future__ import annotations

import io
import os
import sys
import time
import types
from contextlib import redirect_stdout
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import launch_all as la  # noqa: E402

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


class _Popen:
    """假的子进程：只要能给出 pid 就够了。"""

    def __init__(self, pid: int):
        self.pid = pid

    def poll(self):
        return None


class _FakeSubprocess:
    """接住 `subprocess.run([...taskkill...])`，只记账不执行。"""

    def __init__(self):
        self.calls: list[list[str]] = []

    def run(self, argv, **_kw):
        self.calls.append([str(a) for a in argv])
        return None


def run_case(name: str, *, env_no_gate: bool, cmdline: str, want_pid: int,
             label: str = "桌宠监听") -> tuple[bool, list[list[str]], list[int], str]:
    """跑一次 start_guarded，返回 (是否起了新进程, taskkill 调用, 新 pid, stdout)。"""
    old_env = os.environ.pop("SHENYING_PET_NO_GATE", None)
    if env_no_gate:
        os.environ["SHENYING_PET_NO_GATE"] = "1"

    fake_sub = _FakeSubprocess()
    started: list[int] = []
    real = (la.running_pid, la.cmdline_of, la.subprocess, la.time, la.remember_pid)

    def _fake_fn(_c, _base):
        started.append(9000 + len(started))
        return _Popen(started[-1])

    la.running_pid = lambda _n: want_pid
    la.cmdline_of = lambda _pid: cmdline
    la.subprocess = fake_sub
    la.time = types.SimpleNamespace(sleep=lambda _s: None, time=time.time)
    la.remember_pid = lambda _n, _p: None
    try:
        buf = io.StringIO()
        with redirect_stdout(buf):
            proc = la.start_guarded(name, label, _fake_fn, {}, "http://127.0.0.1:8000")
        out = buf.getvalue()
    finally:
        (la.running_pid, la.cmdline_of, la.subprocess, la.time,
         la.remember_pid) = real
        if old_env is None:
            os.environ.pop("SHENYING_PET_NO_GATE", None)
        else:
            os.environ["SHENYING_PET_NO_GATE"] = old_env

    return bool(proc), fake_sub.calls, started, out


def _killed_pid(calls: list[list[str]]) -> int | None:
    for argv in calls:
        if argv and argv[0].lower() == "taskkill":
            try:
                return int(argv[argv.index("/PID") + 1])
            except (ValueError, IndexError):
                return None
    return None


def main() -> int:
    print("== 旧 pet 带 --no-meeting-gate，这次也要 no-gate → 不动 ==")
    started, calls, pids, out = run_case("pet", env_no_gate=True,
                                         cmdline="python mic_cue.py --no-meeting-gate",
                                         want_pid=4242)
    check(started is False, "没起新进程")
    check(calls == [], "没有 taskkill", str(calls))
    check("[skip]" in out and "门控参数一致" in out, "日志说参数一致", out.strip()[:70])
    check("already" not in out.lower(), "没走通用那句（pet 走专门分支）", out.strip()[:70])

    print("== 旧 pet 不带，这次要 no-gate → 换新 ==")
    started, calls, pids, out = run_case("pet", env_no_gate=True,
                                         cmdline="python mic_cue.py --recheck --quiet",
                                         want_pid=4243)
    check(started is True, "起了新进程")
    check(_killed_pid(calls) == 4243, "taskkill 打的是旧 pid", str(calls))
    check(calls and calls[0][1:4] == ["/PID", "4243", "/T"], "taskkill 参数形状", str(calls[:1]))
    check(pids == [9000], "新进程唯一", str(pids))
    check("[fix]" in out and "先停掉再起" in out, "日志说先停后起", out.strip()[:70])

    print("== 旧 pet 带 no-gate，这次不带（默认带门控）→ 也要换 ==")
    started, calls, pids, out = run_case("pet", env_no_gate=False,
                                         cmdline="python mic_cue.py --no-meeting-gate",
                                         want_pid=4244)
    check(started is True, "起了新进程")
    check(_killed_pid(calls) == 4244, "taskkill 打的是旧 pid", str(calls))
    check("[fix]" in out, "日志是 [fix]")

    print("== 旧 pet 不带，这次也不带 → 不动 ==")
    started, calls, pids, out = run_case("pet", env_no_gate=False,
                                         cmdline="python mic_cue.py", want_pid=4245)
    check(started is False and calls == [], "不动、不杀", f"{started} {calls}")

    print("== cmdline_of 返回空串（权限受限）→ 必须换新（2号 20:35 那行） ==")
    started, calls, pids, out = run_case("pet", env_no_gate=True, cmdline="",
                                         want_pid=4246)
    check(started is True, "查不到命令行也起新的（不静默跳过）")
    check(_killed_pid(calls) == 4246, "先把查不清的那个停掉", str(calls))
    check("[fix]" in out, "日志是 [fix]")

    print("== 反向：查不到命令行 + 这次不带 → 也换新 ==")
    started, calls, pids, out = run_case("pet", env_no_gate=False, cmdline="",
                                         want_pid=4247)
    check(started is True and _killed_pid(calls) == 4247, "同样换新", str(calls))

    print("== 非 pet（悬浮球）→ 只判存活，不查命令行 ==")
    started, calls, pids, out = run_case("ball", env_no_gate=True,
                                         cmdline="python ball_state_host.py",
                                         want_pid=4248, label="悬浮球")
    check(started is False, "已在跑就不起第二份")
    check(calls == [], "不 taskkill")
    check("已在跑" in out, "走的是通用那句日志", out.strip()[:70])

    print("== 没有旧进程 → 直接起，不查命令行 ==")
    started, calls, pids, out = run_case("pet", env_no_gate=True, cmdline="",
                                         want_pid=0)
    check(started is True and pids == [9000], "起了新的", str(pids))
    check(calls == [], "没有 taskkill", str(calls))

    print("== 源码形状（防止改回去） ==")
    src = (HERE / "launch_all.py").read_text(encoding="utf-8")
    check("if not cmd or has != want:" in src, "空命令行当不一致的那行在")
    check("if cmd and has != want:" not in src, "没有退回旧写法")
    check(src.count("SHENYING_PET_NO_GATE") >= 1, "环境变量名没改")

    print(f"\n结果：{_pass} 通过 / {_fail} 失败")
    return 0 if _fail == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
