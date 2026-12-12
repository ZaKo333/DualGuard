"""第二个启动器不许把正在跑的一套顶掉（12-12 现场事故的回归用例）。

事故：用户 14:05 起了一整套（`8000=28128`、`20091=31576`），只开客户端没点「开始采集」，
所以 `:8770` 没 LISTEN。再点一次 `DualGuard.exe` 时，那条「已经在运行」的捷径要求
`20091 + 8000 + 8770` 三个都在听 ⇒ 判定"没在跑" ⇒ 起全套 ⇒ 老的一路被杀、端口换主
（`8000=2760`、`20091=2608`），用户只看到界面短暂重连，会话归零。

修法：判据改成 `RUNNING_PORTS`（上游 + 服务端），采集口不再参与；
半死状态（服务端在听、上游没起）先打一句 `[warn]` 说明"下面会接管"。

本用例钉四件事：
1. `RUNNING_PORTS` 里没有 `CAPTURE`/8770；
2. `:8770` 没在听 也照样走「已经在运行」捷径（不调任何 start_*）；
3. 两个都在听 同样走捷径（回归：别把它改回去）；
4. `partial_stack_warning()` 三个分支（半死/完整/都没起）的文案与返回。

跑法：`python tools\\test_single_launch.py`（纯 mock，不起进程、不碰端口）
"""
from __future__ import annotations

import io
import sys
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


class _Boom:
    """任何"起进程"的动作被调用就算失败：这条路本该直接返回。"""

    def __init__(self, what: str):
        self.what = what

    def __call__(self, *_a, **_k):
        raise AssertionError(f"不该走到起 {self.what}")


def run_launcher(listening: set[int], argv: list[str] | None = None,
                 shell_up: bool = False) -> tuple[int, str]:
    """跑一次 main()，只放行"已经在运行"那条捷径。"""
    real = (la.port_listening, la.start_shell, la.start_capture_host, la.start_upstream,
            la.start_server, la.start_guarded, la._lock_holder, la.cfg, la._console_guard,
            la.shell_running)
    calls: list[str] = []

    def _listening(p: int) -> bool:
        return int(p) in listening

    def _shell(_c, _base, hold=False):
        calls.append(f"shell:hold={hold}")
        return None

    la.port_listening = _listening
    la.start_shell = _shell
    la.start_capture_host = _Boom("capture_host")
    la.start_upstream = _Boom("upstream")
    la.start_server = _Boom("server")
    la.start_guarded = _Boom("guarded")
    la._lock_holder = lambda: 0
    la.shell_running = lambda: shell_up      # 打桩：这台机器上有没有监控台，
                                             # 不打桩会去查真实 electron 进程
    la._console_guard = lambda **_k: None
    la.cfg = lambda: {"PORT_OURS": 8000, "PORT_FACE": 20091, "CAPTURE": 8770,
                      "SUITE": "R:/fake", "PORT_LIVE": 20090}
    try:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = la.main(argv if argv is not None else ["--no-client"])
        out = buf.getvalue()
    finally:
        (la.port_listening, la.start_shell, la.start_capture_host, la.start_upstream,
         la.start_server, la.start_guarded, la._lock_holder, la.cfg,
         la._console_guard, la.shell_running) = real
    return rc, out + f"\n[calls] {calls}"


def main() -> int:
    print("== 1. RUNNING_PORTS 不含采集口 ==")
    keys = [k for k, _ in la.RUNNING_PORTS]
    ports = [p for _, p in la.RUNNING_PORTS]
    check("CAPTURE" not in keys, "键里没有 CAPTURE", str(keys))
    check(8770 not in ports, "端口里没有 8770", str(ports))
    check(ports == [20091, 8000], "就是上游 + 服务端", str(ports))
    src = (HERE / "launch_all.py").read_text(encoding="utf-8")
    check('("CAPTURE", 8770)' not in src, "源码里没有把采集口塞回判据")

    print("== 2. 8770 没在听（本次事故现场）→ 仍走「已经在运行」 ==")
    rc, out = run_launcher({8000, 20091})
    check(rc == 0, "返回 0", str(rc))
    check("已经在运行" in out, "打印了已经在运行", out.strip().splitlines()[-1] if out.strip() else "")
    check("8800" not in out and "8770" not in out.split("[calls]")[0],
          "提示里不再列 8770", out.split("[calls]")[0].strip()[:80])
    check("['shell:hold=True']" in out, "只把壳叫起来（hold=True），没起服务", out.split("[calls]")[-1].strip())

    print("== 3. 三个都在听 → 同样走捷径（回归） ==")
    rc, out = run_launcher({8000, 20091, 8770})
    check(rc == 0 and "已经在运行" in out, "返回 0 且提示已经在运行")
    check("['shell:hold=True']" in out, "只把壳叫起来，没起服务", out.split("[calls]")[-1].strip())

    print("== 5. 监控台已经在跑 → 不再拉第二份壳 ==")
    rc, out = run_launcher({8000, 20091, 8770}, shell_up=True)
    check(rc == 0, "返回 0", str(rc))
    check("监控台已经在运行" in out, "提示切窗口而不是再起一份", out.strip()[:100])
    check("['shell:hold=True']" not in out, "没有重复 start_shell", out.split("[calls]")[-1].strip())

    print("== 4. partial_stack_warning 三个分支 ==")
    c = {"PORT_OURS": 8000, "PORT_FACE": 20091}
    real_pl = la.port_listening

    la.port_listening = lambda p: int(p) in {8000}
    w1 = la.partial_stack_warning(c)
    check(w1.startswith("[warn]") and "不完整" in w1 and "接管" in w1, "半死：提示接管", w1)

    la.port_listening = lambda p: int(p) in {8000, 20091}
    w2 = la.partial_stack_warning(c)
    check(w2 == "", "完整：不说话", repr(w2))

    la.port_listening = lambda p: False
    w3 = la.partial_stack_warning(c)
    check(w3 == "", "都没起：不说话（正常冷启动）", repr(w3))

    la.port_listening = lambda p: int(p) in {20091}
    w4 = la.partial_stack_warning(c)
    check(w4 == "", "只有上游在听：也不说话（服务端待起）", repr(w4))
    la.port_listening = real_pl

    print(f"\n结果：{_pass} 通过 / {_fail} 失败")
    return 0 if _fail == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
