"""复核器离线回归：窗口聚合、单飞、超时、结果采信策略。

不碰网络、不碰模型——用一个假后端把时序问题逼出来。
跑：python tools\\test_recheck.py
"""

from __future__ import annotations

import asyncio
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server.core.recheck import (  # noqa: E402
    NullRecheck,
    RecheckBackend,
    Rechecker,
    RecheckOutcome,
)

fails: list[str] = []
checks = 0


def check(ok: bool, name: str, detail: str = "") -> None:
    global checks
    checks += 1
    print(f"[{'PASS' if ok else 'FAIL'}] {name}{(' — ' + detail) if detail else ''}")
    if not ok:
        fails.append(name)


async def wait_until(pred, timeout_s: float = 8.0, poll_s: float = 0.02) -> bool:
    """等到条件成立，而不是死等固定秒数。

    2026-12-02：这台机器在 PyInstaller 构建 + 上游推理同时跑时，事件循环被饿着，
    原来写的 `await asyncio.sleep(0.25)` 会"睡够了但复核协程还没轮到"→
    test_recheck 偶发整片红（单跑又全过）。固定睡眠测的是机器忙不忙，
    不是代码对不对；改成轮询条件，慢就多等一会儿。
    """
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout_s:
        if pred():
            return True
        await asyncio.sleep(poll_s)
    return pred()


class FakeBackend(RecheckBackend):
    name = "fake"
    available = True
    reason = ""

    def __init__(self, p: float = 0.95, verdict: str = "ai", sleep_s: float = 0.0):
        self.p = p
        self.verdict = verdict
        self.sleep_s = sleep_s
        self.calls = 0
        self.last_frames = 0
        # 并发度：B-4 之后调度器保证"同一时刻只有一个后端调用"，
        # 用它来证明没有并发，而不是靠看 calls 总数猜。
        self.max_concurrent = 0
        self._live = 0
        self._lock = threading.Lock()

    def analyze(self, frames, meta):
        with self._lock:
            self.calls += 1
            self.last_frames = len(frames)
            self._live += 1
            self.max_concurrent = max(self.max_concurrent, self._live)
        try:
            if self.sleep_s:
                time.sleep(self.sleep_s)
            return RecheckOutcome(p_fake=self.p, verdict=self.verdict, backend=self.name,
                                  frames=len(frames), latency_ms=self.sleep_s * 1000 or 5.0)
        finally:
            with self._lock:
                self._live -= 1


async def case_window() -> None:
    be = FakeBackend()
    rk = Rechecker(be, interval_s=0.05, window_frames=8, min_new_frames=6, timeout_s=2.0)
    for i in range(3):
        rk.feed(b"frame-%d" % i)
    # 负向断言（"还没起"）没法用 wait_until 等，只能给一段观察窗口；
    # 窗口从 0.15s 缩到 0.12s——真正的兜底靠下面那次 wait_until。
    await asyncio.sleep(0.12)
    check(be.calls == 0, "窗口没满时不起复核", f"calls={be.calls}")

    for i in range(5):
        rk.feed(b"frame-%d" % i)
    await wait_until(lambda: be.calls >= 1)
    check(be.calls == 1, "凑够 8 帧后起一次复核", f"calls={be.calls}")
    check(be.last_frames == 8, "窗口长度 = window_frames", f"frames={be.last_frames}")
    # be.calls 是在后端线程里自增的，结论写回要晚一步。这里必须等"状态真的到了"，
    # 不能靠 sleep/立刻读——2026-12-03 之前就是因为时序紧，打包+推理并发时会随机红。
    await wait_until(lambda: rk.latest() is not None)
    latest = rk.latest()
    check(latest is not None and latest["verdict"] == "ai", "结论写回 latest()",
          str(latest))
    check(latest is not None and latest["p_fake"] == 0.95, "p_fake 原样保留")


async def case_single_flight() -> None:
    """B-4 之后"单飞"的含义变了：不是"忙就跳过"，而是"永不并发、只留最新一批"。

    旧实现靠 `skipped_busy` 把后来的批次挡掉；现在它们进容量 1 的队列，
    来不及的那批记 `dropped`。不变的是：同一时刻只有一个后端调用在跑。
    """
    be = FakeBackend(sleep_s=0.4)
    rk = Rechecker(be, interval_s=0.05, window_frames=8, min_new_frames=1, timeout_s=5.0)
    # 灌 1.2 秒的帧：interval 下限 0.2s 而单轮要 0.4s，第三批开始必然来不及
    for i in range(60):
        rk.feed(b"x%d" % i)
        await asyncio.sleep(0.02)
    await wait_until(lambda: rk.stats.dropped >= 1)
    check(be.max_concurrent <= 1, "不并发：同一时刻只有一个后端调用", f"max={be.max_concurrent}")
    check(rk.stats.dropped >= 1, "来不及的批次记 dropped", f"dropped={rk.stats.dropped}")
    check(rk.stats.skipped_busy == 0, "不再有 skipped_busy（忙等状态已删除）",
          f"skipped={rk.stats.skipped_busy}")


async def case_timeout() -> None:
    """B-4 之后"超时"不再是失败：慢轮仍采纳结论，只记 `slow`。

    理由见 server/core/latest_worker.py：`wait_for` 杀不掉线程，掐掉它的结果
    只会让我们既丢了结论、又留着线程。
    """
    be = FakeBackend(sleep_s=1.0)
    rk = Rechecker(be, interval_s=0.1, window_frames=4, min_new_frames=1, timeout_s=0.15)
    for i in range(4):
        rk.feed(b"t%d" % i)
    await wait_until(lambda: rk.stats.ok >= 1)
    check(rk.stats.slow >= 1, "慢轮被记下来", f"slow={rk.stats.slow}")
    check(rk.stats.timeouts == 0, "不再有 timeouts（字段保留恒 0）",
          f"timeouts={rk.stats.timeouts}")
    latest = rk.latest()
    check(latest is not None and latest["verdict"] == "ai",
          "慢轮结论仍被采纳（不退回 uncertain）", str(latest))
    check(latest is not None and latest["p_fake"] == 0.95, "慢轮分数原样保留", str(latest))
    # 线程忙时新批次进队列，不并发。负向断言：只能说"看一会儿没并发"。
    check(be.max_concurrent <= 1, "线程忙时不并发", f"max={be.max_concurrent}")


async def case_escalation() -> None:
    be = FakeBackend(p=0.95, verdict="ai")
    rk = Rechecker(be, interval_s=0.05, window_frames=4, min_new_frames=1, timeout_s=2.0,
                   fake_threshold=0.85, escalate_grey=True)
    for i in range(4):
        rk.feed(b"e%d" % i)
    await wait_until(lambda: rk.latest() is not None)
    check(rk.should_escalate("grey"), "灰区 + 复核 ai → 应当升级")
    check(rk.should_escalate("low"), "低区 + 复核 ai → 应当升级")
    check(not rk.should_escalate("high"), "已经是高危就不重复升级")
    check(not rk.should_escalate(""), "没有融合档位时不升级")

    be2 = FakeBackend(p=0.2, verdict="human")
    rk2 = Rechecker(be2, interval_s=0.05, window_frames=4, min_new_frames=1, timeout_s=2.0)
    for i in range(4):
        rk2.feed(b"h%d" % i)
    await wait_until(lambda: rk2.latest() is not None)
    check(not rk2.should_escalate("grey"),
          "复核说真人**不**降级（找不到伪造痕迹 ≠ 清白）")

    be3 = FakeBackend(p=0.6, verdict="ai")
    rk3 = Rechecker(be3, interval_s=0.05, window_frames=4, min_new_frames=1, timeout_s=2.0,
                    fake_threshold=0.85)
    for i in range(4):
        rk3.feed(b"m%d" % i)
    await wait_until(lambda: rk3.latest() is not None)
    check(not rk3.should_escalate("grey"), "复核 ai 但 p 低于阈值 → 不升级",
          f"p={be3.p}")


async def case_degraded_linkage() -> None:
    """退化联动：画面明显磨皮时，同样的 p_fake 不该被同等采信。"""
    be = FakeBackend(p=0.90, verdict="ai")
    rk = Rechecker(be, interval_s=0.05, window_frames=4, min_new_frames=1, timeout_s=2.0,
                   fake_threshold=0.85)
    for i in range(4):
        rk.feed(b"d%d" % i, {"grade": 2, "name": "明显磨皮/降噪"})
    await wait_until(lambda: rk.latest() is not None)
    latest = rk.latest()
    check(latest is not None and "磨皮" in latest["note"],
          "重度退化原因写进复核 note", str(latest and latest["note"]))
    # 0.90 过了原阈值 0.85，但重度磨皮下门槛抬到 0.95，所以不升级
    check(not rk.should_escalate("grey"), "重度磨皮下 0.90 不再直接升级",
          f"p={be.p} grade={rk.info()['grade']}")

    be2 = FakeBackend(p=0.97, verdict="ai")
    rk2 = Rechecker(be2, interval_s=0.05, window_frames=4, min_new_frames=1, timeout_s=2.0,
                    fake_threshold=0.85)
    for i in range(4):
        rk2.feed(b"d%d" % i, {"grade": 2})
    await wait_until(lambda: rk2.latest() is not None)
    check(rk2.should_escalate("grey"), "重度磨皮下 0.97 仍然升级（只是门槛更高）")

    be3 = FakeBackend(p=0.90, verdict="ai")
    rk3 = Rechecker(be3, interval_s=0.05, window_frames=4, min_new_frames=1, timeout_s=2.0,
                    fake_threshold=0.85)
    for i in range(4):
        rk3.feed(b"c%d" % i, {"grade": 0})
    await wait_until(lambda: rk3.latest() is not None)
    check(rk3.should_escalate("grey"), "清晰画面下 0.90 照常升级")


async def case_null_backend() -> None:
    rk = Rechecker(NullRecheck("没接"), interval_s=0.05, window_frames=4, min_new_frames=1)
    for i in range(4):
        rk.feed(b"n%d" % i)
    await wait_until(lambda: rk.latest() is not None)
    latest = rk.latest()
    check(latest is not None and latest["verdict"] == "uncertain",
          "空后端返回 uncertain", str(latest))
    check(rk.info()["available"] is False, "info 里标不可用")


async def main() -> int:
    await case_window()
    await case_single_flight()
    await case_timeout()
    await case_escalation()
    await case_degraded_linkage()
    await case_null_backend()
    print()
    if fails:
        print(f"{len(fails)} 项失败：" + "；".join(fails))
        return 1
    print(f"全部 {checks} 项通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
