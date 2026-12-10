"""单实例闸的自测：抢、拒、释放、陈旧 pid 回收。

为什么值得单独测：这两个进程（桌宠 / 悬浮球）**重复启动不会报错**，只会出现
两套 UI、两份轮询、或者两个进程抢同一个回环设备 —— 表现是"球发白/声音忽有忽无"，
排查成本很高（12-09 就踩过两次）。所以把闸门本身钉住。
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))

import single_instance as si  # noqa: E402

n_ok = 0
n_bad = 0


def check(cond, msg: str) -> None:
    global n_ok, n_bad
    if cond:
        n_ok += 1
        print(f"  [ok] {msg}")
    else:
        n_bad += 1
        print(f"  [XX] {msg}")


def main() -> int:
    name = "_selftest_instance"
    p = si.pid_path(name)
    p.unlink(missing_ok=True)

    print("一、首次抢到")
    ok, pid = si.claim(name)
    check(ok is True, "第一次 claim 返回 True")
    check(pid == os.getpid(), "pid 是自己的")
    check(si.read_pid(name) == os.getpid(), "pid 文件写的是自己")
    check(si.pid_alive(os.getpid()) is True, "pid_alive(自己) 为 True")

    print("二、别人在跑时抢不到")
    # 换一个"别人"的 pid：用一个真实存活但不同的进程（父进程）
    other = os.getppid() if os.getppid() not in (0, os.getpid()) else 1
    p.write_text(str(other), encoding="utf-8")
    if si.pid_alive(other):
        ok2, who = si.claim(name)
        check(ok2 is False, "已有活实例时 claim 返回 False")
        check(who == other, "返回的是那个活实例的 pid")
        check(si.read_pid(name) == other, "抢失败时**不改写** pid 文件")
    else:
        print("  [skip] 拿不到一个存活的“别人” pid（父进程已退），跳过本节")

    print("三、陈旧 pid 会被回收")
    # 找一个肯定不存在的 pid：开一个子进程立刻结束，复用它的 pid 号
    dead = subprocess.Popen([sys.executable, "-c", "pass"],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    dead.wait()
    p.write_text(str(dead.pid), encoding="utf-8")
    check(si.pid_alive(dead.pid) is False, "刚退出的子进程 pid_alive 为 False")
    ok3, pid3 = si.claim(name)
    check(ok3 is True, "陈旧 pid 下 claim 成功")
    check(pid3 == os.getpid() and si.read_pid(name) == os.getpid(), "pid 文件被自己接管")

    print("四、释放只删自己的")
    p.write_text("1", encoding="utf-8")           # 假装是别人的 pid
    si.release(name)
    check(p.exists(), "pid 文件不是自己时，release 不删")
    p.write_text(str(os.getpid()), encoding="utf-8")
    si.release(name)
    check(not p.exists(), "pid 文件是自己时，release 删掉")

    print("五、两个进程真跑一遍（用子进程，不靠本进程模拟）")
    # 子进程 A：抢到后睡 3 秒；子进程 B：同一名字，应当立刻退出 3
    code = (
        "import sys, time; sys.path.insert(0, r'%s');"
        "import single_instance as si;"
        "ok, other = si.claim('_selftest_sub');"
        "print('A' if ok else 'B', other, flush=True);"   # flush 必须有：否则 readline 会等到进程退出才拿到
        "ok and time.sleep(5)"
    ) % str(TOOLS)
    a = subprocess.Popen([sys.executable, "-c", code],
                         stdout=subprocess.PIPE, text=True, encoding="utf-8")
    try:
        line_a = a.stdout.readline().strip() if a.stdout else ""
        check(line_a.startswith("A"), f"子进程 A 抢到（输出 {line_a!r}）")
        b = subprocess.run([sys.executable, "-c", code], capture_output=True,
                           text=True, encoding="utf-8", timeout=30)
        check(b.returncode == 0, "子进程 B 正常退出（不崩）")
        check(b.stdout.strip().startswith("B"), f"子进程 B 抢失败（输出 {b.stdout.strip()!r}）")
    finally:
        a.wait(timeout=30)
        si.pid_path("_selftest_sub").unlink(missing_ok=True)

    print()
    print(f"通过 {n_ok} / 失败 {n_bad}")
    return 0 if n_bad == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
