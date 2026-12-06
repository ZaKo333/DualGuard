"""只留最新一批的常驻执行器（复核链路专用，B-4）。

为什么不用 ``asyncio.wait_for(asyncio.to_thread(...))``
------------------------------------------------------
``wait_for`` 只能取消 **await**，杀不掉线程。超时之后那个线程还在跑，
而原来的实现又靠 ``_thread_alive`` 单飞标志挡后续批次，于是：

* 一次慢轮 → 后续几轮全变成 ``skipped_busy``；
* 上游其实每次都跑完了，只是我们把结果丢了；
* 界面上表现为长时间「等待复核」，但日志里既没有 timeout 也没有 error。

改成"一个常驻线程 + 容量 1 的队列"：

* ``submit()`` 只做 ``put_nowait``，**主链路永不等上游**（事件循环不被阻塞）；
* 队列满时丢**最旧**的那批并累加 ``dropped``——复核只关心最新画面，
  落后三批的结论本来就没有展示价值；
* 结果通过 ``loop.call_soon_threadsafe`` 回到事件循环线程再交给回调，
  回调里再判断"是不是本会话 / 是不是太旧"，避免旧结果覆盖新结论。

这台机器上复核是 CPU 推理，并发跑两批只会让两批都变慢，
所以这里刻意**不做并发**，只做"不排队、不阻塞、不丢线程"。
"""

from __future__ import annotations

import asyncio
import queue
import threading
import time
from typing import Any, Callable


_SENTINEL = object()


class LatestOnlyWorker:
    """单线程执行器：队列容量 1，满了丢最旧。

    参数
    ----
    name
        只用于日志与调试。
    runner
        在**工作线程**里跑的同步函数：``runner(payload) -> result``，允许抛异常。
    on_result
        在**事件循环线程**里跑的回调：``on_result(payload, result, error, elapsed_s)``。
        ``error`` 非空时 ``result`` 为 None。回调里的异常会被吞掉并打日志——
        一个失败的回调不该把工作线程带走。
    """

    def __init__(
        self,
        name: str,
        runner: Callable[[Any], Any],
        on_result: Callable[[Any, Any, BaseException | None, float], None],
    ) -> None:
        self.name = name
        self._runner = runner
        self._on_result = on_result

        self._queue: "queue.Queue[Any]" = queue.Queue(maxsize=1)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None

        # 统计：submitted 是"想提交的次数"，dropped 是"因为来不及而丢掉的"，done 是"真正跑完的"
        self.submitted = 0
        self.dropped = 0
        self.done = 0
        self.errors = 0

    # ------------------------------------------------------------ 生命周期

    def start(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        """启动工作线程。可重复调用（幂等）。"""
        if loop is not None:
            self._loop = loop
        elif self._loop is None:
            try:
                self._loop = asyncio.get_running_loop()
            except RuntimeError:
                self._loop = None
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop_body, name=f"{self.name}-worker", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 2.5) -> None:
        """通知线程退出并等它一会儿。

        ``daemon=True`` 保证进程退出时不会被这个线程挂住：上游卡在 socket 上
        最多等它超时，而不是让关服务变成"三分钟没反应"。
        """
        self._stop.set()
        # 先清空队列再塞哨兵：哨兵不能被 dropped 掉
        try:
            while True:
                self._queue.get_nowait()
        except queue.Empty:
            pass
        try:
            self._queue.put_nowait(_SENTINEL)
        except queue.Full:  # pragma: no cover - 理论上不会发生
            pass
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=timeout)

    @property
    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    # ------------------------------------------------------------ 提交

    def submit(self, payload: Any) -> bool:
        """非阻塞提交。返回 True 表示"这一批会跑"，False 表示"被更新的批次顶掉"。

        注意返回值只描述"这次入队"的结果：队列容量 1，所以要么入队成功，
        要么先丢掉旧的那一批再入队。两种情况都不会阻塞调用方。
        """
        with self._lock:
            self.submitted += 1
            try:
                self._queue.put_nowait(payload)
                return True
            except queue.Full:
                pass
            # 丢最旧：get_nowait 与 put_nowait 之间不会有第二个生产者（有锁）
            try:
                self._queue.get_nowait()
                self.dropped += 1
            except queue.Empty:  # pragma: no cover - 有锁保护，理论到不了
                pass
            try:
                self._queue.put_nowait(payload)
                return True
            except queue.Full:  # pragma: no cover
                self.dropped += 1
                return False

    def stats(self) -> dict:
        with self._lock:
            return {
                "submitted": self.submitted,
                "dropped": self.dropped,
                "done": self.done,
                "errors": self.errors,
                "alive": self.alive,
            }

    # ------------------------------------------------------------ 线程体

    def _loop_body(self) -> None:
        while not self._stop.is_set():
            try:
                payload = self._queue.get(timeout=0.2)
            except queue.Empty:
                continue
            if payload is _SENTINEL:
                break
            t0 = time.perf_counter()
            result = None
            error: BaseException | None = None
            try:
                result = self._runner(payload)
            except BaseException as e:  # noqa: BLE001 - 线程不能因为一次失败就死
                error = e
            elapsed = time.perf_counter() - t0
            with self._lock:
                if error is None:
                    self.done += 1
                else:
                    self.errors += 1
            self._deliver(payload, result, error, elapsed)

    def _deliver(self, payload: Any, result: Any, error: BaseException | None, elapsed: float) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            # 没有事件循环（脚本/探针/桌宠常驻线程）时直接在 worker 线程里回调。
            # 之前这里直接 return，结果就是"轮次在跑、latest() 永远是 None"——
            # tool 侧联调时表现为 thinking 必然超时，而 stats.runs 又是 0，极难查。
            self._invoke(payload, result, error, elapsed)
            return
        try:
            loop.call_soon_threadsafe(self._invoke, payload, result, error, elapsed)
        except RuntimeError:  # 循环在 call_soon_threadsafe 与真正执行之间关了
            self._invoke(payload, result, error, elapsed)

    def _invoke(self, payload: Any, result: Any, error: BaseException | None, elapsed: float) -> None:
        try:
            self._on_result(payload, result, error, elapsed)
        except Exception as e:  # noqa: BLE001 - 回调失败不该影响工作线程
            print(f"[{self.name}] 结果回调异常：{type(e).__name__}: {e}", flush=True)
