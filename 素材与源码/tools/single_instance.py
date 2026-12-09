"""单实例闸：抢 `out\\<name>.pid`，抢不到就退出（而不是起第二份）。

为什么需要（2026-12-09 实测两次）：
- `tools/launch_all.py` 用 `out\\*.pid` 记账避免二次启动，但**手工起的实例不写 pid**，
  于是它看不到、又起一份 —— 实测出现过两颗球（`ball_state_host`）和两套 `mic_cue`
  抢同一个回环设备，表现是"球发白/声音忽有忽无"，很难归因。
- 反过来，手工 `Stop-Process` 掉的那份没清 pid 文件，launch_all 读到陈旧 pid 会先
  `pid_alive()` 复查（它自己会清），但别的工具不一定。

所以让被管的进程自己记账：启动时抢、退出时清。PID 归属在文件里，谁抢到谁是唯一实例。

用法（进程入口处）：

    from single_instance import claim, release   # tools/ 在同目录，直接 import
    ok, other = claim("pet")
    if not ok:
        print(f"[mic] 已经有一份在跑（pid={other}），本进程退出", flush=True)
        return 3
    atexit.register(lambda: release("pet"))

`claim()` 与 launch_all 的 `running_pid()` 兼容：文件内容是裸 PID，读法一致。
"""

from __future__ import annotations

import os
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "out"


def pid_alive(pid: int) -> bool:
    """PID 还活着吗。Windows 用 OpenProcess（os.kill 在 Windows 上是 TerminateProcess）。"""
    if not pid or pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except Exception:  # noqa: BLE001
            return False
    import ctypes

    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    try:
        code = ctypes.c_ulong(0)
        if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
            return False
        return code.value == 259               # STILL_ACTIVE
    finally:
        k32.CloseHandle(h)


def pid_path(name: str) -> Path:
    return OUT / f"{name}.pid"


def read_pid(name: str) -> int:
    try:
        return int(pid_path(name).read_text(encoding="utf-8").strip() or 0)
    except Exception:  # noqa: BLE001
        return 0


def claim(name: str) -> tuple[bool, int]:
    """抢实例。(True, 自己的 pid) = 抢到；(False, 别人的 pid) = 已有人在跑。"""
    prev = read_pid(name)
    if prev and prev != os.getpid() and pid_alive(prev):
        return False, prev
    OUT.mkdir(parents=True, exist_ok=True)
    pid_path(name).write_text(str(os.getpid()), encoding="utf-8")
    return True, os.getpid()


def release(name: str) -> None:
    """退出时清 pid——只在文件里的 pid 是自己时才删，别把别人的删了。"""
    if read_pid(name) == os.getpid():
        try:
            pid_path(name).unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            pass
