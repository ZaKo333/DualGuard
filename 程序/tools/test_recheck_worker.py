"""B-4 复核超时根治的回归用例：只留最新一批的调度器。

背景见 `server/core/latest_worker.py` 的模块注释：
原来 `asyncio.wait_for(asyncio.to_thread(...))` 掐掉的只是 await，
线程还在跑，于是"超时"表现为后续批次全被 `skipped_busy` 挡掉、
界面长时间「等待复核」，而上游其实每次都跑完了。

跑法：
    python tools\\test_recheck_worker.py
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server.core.latest_worker import LatestOnlyWorker  # noqa: E402
from server.core.recheck import RecheckBackend, RecheckOutcome, Rechecker  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, cond: bool, extra: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"[OK]   {name}" + (f" —— {extra}" if extra else ""), flush=True)
    else:
        FAIL += 1
        print(f"[FAIL] {name}" + (f" —— {extra}" if extra else ""), flush=True)


class SlowBackend(RecheckBackend):
    """可控的假上游：sleep 一下再给结论。"""

    name = "fake"

    def __init__(self, delay: float = 0.0, p: float = 0.42, boom: bool = False) -> None:
        self.delay = delay
        self.p = p
        self.boom = boom
        self.calls = 0

    @property
    def available(self) -> bool:
        return True

    @property
    def reason(self) -> str:
        return ""

    def analyze(self, frames, meta):  # type: ignore[override]
        self.calls += 1
        if self.delay:
            time.sleep(self.delay)
        if self.boom:
            raise RuntimeError("上游炸了")
        return RecheckOutcome(verdict="human" if self.p < 0.5 else "ai",
                              p_fake=self.p, backend=self.name, frames=len(frames),
                              latency_ms=self.delay * 1000)


class MissBackend(RecheckBackend):
    """假上游：永远回「2102 未检测到人脸」（p_fake=None 即无效轮次）。"""

    name = "fake-miss"

    @property
    def available(self) -> bool:
        return True

    @property
    def reason(self) -> str:
        return ""

    def analyze(self, frames, meta):  # type: ignore[override]
        return RecheckOutcome(verdict=None, p_fake=None, backend=self.name,
                              frames=len(frames), latency_ms=20.0,
                              note="code=2102 msg=未检测到人脸")


# ---------------------------------------------------------------- 用例

async def case_basic() -> None:
    got: list = []
    w = LatestOnlyWorker("t1", lambda p: p * 2, lambda p, r, e, s: got.append((p, r, e)))
    w.start(asyncio.get_running_loop())
    w.submit(21)
    for _ in range(100):
        if got:
            break
        await asyncio.sleep(0.01)
    check("回调收到结果", got == [(21, 42, None)], f"got={got}")
    w.stop()


async def case_submit_not_blocking() -> None:
    w = LatestOnlyWorker("t2", lambda p: time.sleep(0.5), lambda p, r, e, s: None)
    w.start(asyncio.get_running_loop())
    t0 = time.perf_counter()
    for i in range(3):
        w.submit(i)
    dt = time.perf_counter() - t0
    check("submit 不被上游拖住", dt < 0.05, f"3 次提交耗时 {dt * 1000:.1f}ms")
    w.stop()


async def case_latest_only() -> None:
    done: list = []
    w = LatestOnlyWorker("t3", lambda p: (time.sleep(0.15), p)[1],
                         lambda p, r, e, s: done.append(r))
    w.start(asyncio.get_running_loop())
    for i in range(4):
        w.submit(i)
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.5)
    st = w.stats()
    check("只跑最新一批", len(done) <= 2, f"跑了 {done}")
    check("丢弃计数 > 0", st["dropped"] >= 2, f"stats={st}")
    check("最新那批被跑到", done and done[-1] == 3, f"最后一轮={done[-1] if done else None}")
    w.stop()


async def case_error_keeps_alive() -> None:
    errs: list = []
    oks: list = []

    def runner(p):
        if p == 1:
            raise ValueError("boom")
        return p

    w = LatestOnlyWorker("t4", runner, lambda p, r, e, s: (errs if e else oks).append(p))
    w.start(asyncio.get_running_loop())
    w.submit(1)
    await asyncio.sleep(0.15)
    w.submit(2)
    await asyncio.sleep(0.15)
    check("异常被记下且线程不死", errs == [1] and oks == [2], f"errs={errs} oks={oks} 线程存活={w.alive}")
    check("异常计入 errors", w.stats()["errors"] == 1, f"stats={w.stats()}")
    w.stop()


async def case_stop_fast() -> None:
    w = LatestOnlyWorker("t5", lambda p: time.sleep(3), lambda *a: None)
    w.start(asyncio.get_running_loop())
    w.submit("x")
    await asyncio.sleep(0.05)
    t0 = time.perf_counter()
    w.stop(timeout=0.3)
    dt = time.perf_counter() - t0
    check("stop 不被卡住的上游拖死", dt < 1.2, f"stop 用了 {dt:.2f}s")


async def case_rechecker_slow_is_not_failure() -> None:
    bk = SlowBackend(delay=0.25, p=0.77)
    rk = Rechecker(bk, interval_s=0.2, window_frames=2, min_new_frames=1, timeout_s=0.05)
    rk.set_session("s1")
    for _ in range(2):
        rk.feed(b"\xff\xd8fake\xff\xd9")
    await asyncio.sleep(0.6)
    st = rk.stats.snapshot()
    check("慢轮不再算失败", st["timeouts"] == 0 and st["slow"] == 1, f"stats={st}")
    check("慢轮结论仍被采纳", rk.latest() is not None and rk.latest()["p_fake"] == 0.77,
          f"latest={rk.latest()}")
    rk.stop()


async def case_rechecker_dropped() -> None:
    # Rechecker 的 interval_s 有 0.2s 下限（防 12fps 把重模型打满），所以要让队列真的溢出，
    # 上游必须比"两次提交的间隔"慢得多：这里 0.6s/job vs 0.2s/提交。
    bk = SlowBackend(delay=0.6, p=0.42)
    rk = Rechecker(bk, interval_s=0.01, window_frames=2, min_new_frames=1, timeout_s=5.0)
    for _ in range(14):
        rk.feed(b"\xff\xd8a\xff\xd9")
        await asyncio.sleep(0.08)
    await asyncio.sleep(1.3)
    st = rk.stats.snapshot()
    check("来不及的批次被丢而不是排队", st["dropped"] >= 1, f"stats={st}")
    check("没有 skipped_busy（不再有忙等状态）", st["skipped_busy"] == 0, f"stats={st}")
    rk.stop()


async def case_rechecker_stale_session() -> None:
    bk = SlowBackend(delay=0.25, p=0.9)
    rk = Rechecker(bk, interval_s=0.01, window_frames=2, min_new_frames=1, timeout_s=5.0)
    rk.set_session("old")
    for _ in range(2):
        rk.feed(b"\xff\xd8b\xff\xd9")
    await asyncio.sleep(0.1)
    rk.set_session("new")           # 客户端重连：旧结果必须作废
    await asyncio.sleep(0.4)
    st = rk.stats.snapshot()
    check("会话切换后旧结论被丢弃", st["dropped_stale"] == 1 and st["ok"] == 0, f"stats={st}")
    check("没有把旧分当成新结论", rk.latest() is None, f"latest={rk.latest()}")
    rk.stop()


async def case_2102_tiny_split() -> None:
    """2号 18:02：2102 要分「补丁里塞不下人脸」和「有脸但上游认不出」。"""
    bk = MissBackend()
    rk = Rechecker(bk, interval_s=0.01, window_frames=2, min_new_frames=1, timeout_s=5.0)
    # 第一批：补丁短边 150px（塞不下脸），报 2102 属正常
    for _ in range(2):
        rk.feed(b"\xff\xd8b\xff\xd9", {"grade": 0, "face_px": 150})
    await asyncio.sleep(0.3)
    st = rk.stats.snapshot()
    check("150px 补丁的 2102：total=1 tiny=1",
          st["no_face_2102"] == 1 and st["no_face_2102_tiny"] == 1, f"stats={st}")

    # 第二批：384px 补丁仍报 2102 —— 这才是该怀疑框错位/朝向的那一类
    for _ in range(2):
        rk.feed(b"\xff\xd8b\xff\xd9", {"grade": 0, "face_px": 384})
    await asyncio.sleep(0.3)
    st = rk.stats.snapshot()
    check("384px 补丁的 2102：total=2 但 tiny 仍 1",
          st["no_face_2102"] == 2 and st["no_face_2102_tiny"] == 1, f"stats={st}")
    check("tiny 是 total 的子集（不改变老字段语义）",
          st["no_face_2102_tiny"] <= st["no_face_2102"], f"stats={st}")
    rk.stop()


class TimeoutBackend(RecheckBackend):
    """假上游：永远抛 TimeoutError（后端吞掉 urllib 超时的那条路）。"""

    name = "fake-timeout"

    @property
    def available(self) -> bool:
        return True

    @property
    def reason(self) -> str:
        return ""

    def analyze(self, frames, meta):  # type: ignore[override]
        # 真实路径是 RemoteRecheck 自己捕获 urllib 超时、返回"无分数 + note 带 timeout"；
        # 这里照它的形状造，而不是抛异常——抛异常会走 worker 的 errors 分支（那是引擎坏了）。
        return RecheckOutcome(verdict=None, p_fake=None, backend=self.name,
                              frames=len(frames), latency_ms=9000.0,
                              note="复核调用失败：TimeoutError: timed out")


async def case_reason_split() -> None:
    """2号 2026-12-12 19:15：`reason` 要把「磨皮」「没脸」「上游超时」拆开，
    并且磨皮质检要给一个默认为关的「放宽一档」开关。

    这一条只测复核器这半边（计数 + 放宽开关）；`reason_of()` 的判定顺序在
    `tools/test_session_reason.py` 里，两边合起来才是一条完整链路。
    """
    # ① 超时票记 upstream_timeout，不记 no_face_2102
    rk = Rechecker(TimeoutBackend(), interval_s=0.01, window_frames=1,
                   min_new_frames=1, timeout_s=0.01)
    rk.feed(b"\xff\xd8b\xff\xd9", {"grade": 0, "face_px": 384})
    rk.feed(b"\xff\xd8b\xff\xd9", {"grade": 0, "face_px": 384})
    await asyncio.sleep(0.4)
    st = rk.stats.snapshot()
    check("超时票记 upstream_timeout（不混进 2102）",
          st["upstream_timeout"] >= 1 and st["no_face_2102"] == 0, f"stats={st}")
    rk.stop()

    # ② grade>=2 的轮次记 degraded_rounds（每轮一次）
    rk = Rechecker(SlowBackend(p=0.88), interval_s=0.01, window_frames=1,
                   min_new_frames=1, timeout_s=5.0)
    rk.feed(b"\xff\xd8b\xff\xd9", {"grade": 2, "face_px": 384})
    rk.feed(b"\xff\xd8b\xff\xd9", {"grade": 2, "face_px": 384})
    await asyncio.sleep(0.4)
    st = rk.stats.snapshot()
    check("重度磨皮的轮次记 degraded_rounds",
          st["degraded_rounds"] >= 1, f"stats={st}")
    check("磨皮轮次不影响 ok/invalid 记账", st["ok"] >= 1 and st["invalid"] == 0, f"stats={st}")

    # ③ 默认严格：grade2 + p=0.88（>=0.85 但 <0.95）不升级
    check("默认严格：磨皮下 p=0.88 不升级成高危",
          rk.should_escalate("grey") is False, f"grade={rk._grade} thr=+0.10")

    # ④ 打开放宽开关后同一个分数可以升级（这就是 2号 演示前要的那个开关）
    rk2 = Rechecker(SlowBackend(p=0.88), interval_s=0.01, window_frames=1,
                    min_new_frames=1, timeout_s=5.0, relax_degraded=True)
    rk2.feed(b"\xff\xd8b\xff\xd9", {"grade": 2, "face_px": 384})
    rk2.feed(b"\xff\xd8b\xff\xd9", {"grade": 2, "face_px": 384})
    await asyncio.sleep(0.4)
    check("放宽一档：同一分数升级成高危", rk2.should_escalate("grey") is True,
          f"relax={rk2.relax_degraded}")
    check("放宽开关进 info()（2号 能在 /api/model-info 里看到）",
          rk2.info().get("relax_degraded") is True, str(rk2.info().get("relax_degraded")))
    rk.stop()
    rk2.stop()


def case_reprobe_light() -> None:
    """`/api/model-info` 的 reprobe 必须是**轻探 + 节流**。

    2026-12-13 实测：上游没起时 `/api/model-info` 要 12.8 秒（旧 reprobe 每次跑满
    `_probe(attempts=4, delay=1.5)`），而它是被页面轮询调的，页面就卡在"加载中"。
    """
    from server.core.recheck import RemoteRecheck

    rk = RemoteRecheck.__new__(RemoteRecheck)          # 绕开 __init__ 的真探测
    rk.url = "http://127.0.0.1:1"
    rk.key = ""
    rk.endpoint = "/api/v1/detect/cascade"
    rk.timeout_s = 3.0
    rk.available = False
    rk.reason = "x"
    rk._REPROBE_GAP = 10.0
    rk._last_reprobe = 0.0
    calls: "list[tuple[int, float]]" = []

    def fake_probe(attempts: int = 4, delay: float = 1.5) -> None:
        calls.append((attempts, delay))
        rk.available = False

    rk._probe = fake_probe                              # type: ignore[method-assign]
    rk.reprobe()
    rk.reprobe()                                        # 10 秒内第二次：不该再探
    check("轻探：只探 1 次、不退避", calls == [(1, 0.0)], f"calls={calls}")
    check("10 秒内不重复探上游", len(calls) == 1, f"calls={calls}")
    rk.reprobe(force=True)
    check("force=True 才再探", len(calls) == 2, f"calls={calls}")

    # 真探测这条路：端口拒绝连接时应当立即返回（不再 4 次 + 4.5 秒退避）
    import time as _t
    rk._probe = RemoteRecheck._probe.__get__(rk, RemoteRecheck)  # type: ignore[assignment]
    rk._last_reprobe = 0.0
    t0 = _t.perf_counter()
    ok = rk.reprobe()
    spent = _t.perf_counter() - t0
    check("连不上时 reprobe 快速返回（<3s）", spent < 3.0, f"{spent:.2f}s")
    check("连不上时 available 为假且带原因", (ok is False) and bool(rk.reason), f"{ok} {rk.reason}")


async def main() -> int:
    for fn in (
        case_basic,
        case_submit_not_blocking,
        case_latest_only,
        case_error_keeps_alive,
        case_stop_fast,
        case_rechecker_slow_is_not_failure,
        case_rechecker_dropped,
        case_rechecker_stale_session,
        case_2102_tiny_split,
        case_reason_split,
    ):
        try:
            await fn()
        except Exception as e:  # noqa: BLE001
            check(f"{fn.__name__} 未抛异常", False, f"{type(e).__name__}: {e}")
    case_reprobe_light()
    print("=" * 60)
    print(f"通过 {PASS} / 失败 {FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
