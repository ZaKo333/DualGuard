"""复核器：把帧流攒成窗口，交给"重模型"再看一眼。

为什么需要它
-----------
轻量人脸通道每帧出分，快、便宜，但抖得厉害（单帧证据少）；重模型（上游交付的
GenD CLIP-L/14）在 CPU 上单帧 0.7~0.9 秒，12fps 喂过去只能排队，延迟会越滚越大。
所以重模型的定位是**低频、昂贵的第二意见**：

    轻量通道：每帧出分  → 快反馈、驱动界面与 EMA
    复核器 ：每 2s 取最近 8 帧 → 慢而稳，用来确认"这一分到底可不可信"

三条硬规则（都是踩过坑才写下的）
--------------------------------
1. **单飞（single-flight）**：上一次没做完就不起新的。宁可少一次复核，也不要排队。
2. **不挡主链路**：复核在后台 task 里跑，结果只追加到**后续**回包里；本次回包
   不等它。一个 3 秒的复核如果让每帧都等，界面就死了。
3. **超时即弃**：`asyncio.wait_for` 超时后不再等它，但**线程还在跑**——所以用
   `_thread_alive` 挡住下一次启动，避免超时的调用越积越多把 CPU 吃光。

`interval_s` 必须大于 `timeout_ms`，否则每轮都在等上一轮的超时。
"""

from __future__ import annotations

import asyncio
import base64
import json
import threading
import time
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from collections import deque
from dataclasses import dataclass, field
from typing import Any


# ---------------------------------------------------------------- 结果


@dataclass
class RecheckOutcome:
    """一次复核的结论。`p_fake=None` 表示"没得到证据"，不是"判为真人"。"""

    p_fake: float | None = None
    verdict: str = "uncertain"  # "ai" | "human" | "uncertain"
    backend: str = ""
    frames: int = 0
    latency_ms: float = 0.0
    note: str = ""
    round_id: int = 0  # 单调递增的复核轮次号，融合层靠它去重

    def to_dict(self) -> dict:
        return {
            "p_fake": None if self.p_fake is None else round(float(self.p_fake), 4),
            "verdict": self.verdict,
            "backend": self.backend,
            "frames": self.frames,
            "latency_ms": round(self.latency_ms, 1),
            "note": self.note,
            "round_id": int(self.round_id),
        }


def _clamp01(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f != f:  # NaN
        return None
    return max(0.0, min(1.0, f))


# ---------------------------------------------------------------- 后端


class RecheckBackend(ABC):
    """重模型后端。约定：阻塞调用，由调用方放进线程里跑。"""

    name: str = "null"
    available: bool = False
    reason: str = ""

    @abstractmethod
    def analyze(self, frames: list[bytes], meta: dict) -> RecheckOutcome:  # pragma: no cover
        raise NotImplementedError


class NullRecheck(RecheckBackend):
    name = "null"

    def __init__(self, reason: str = "复核器未接入"):
        self.reason = reason

    def analyze(self, frames: list[bytes], meta: dict) -> RecheckOutcome:
        return RecheckOutcome(verdict="uncertain", backend=self.name, frames=len(frames),
                              note=self.reason)


class RemoteRecheck(RecheckBackend):
    """HTTP 复核后端（默认对接上游 rh-ai-detector `/api/v1/detect/cascade`）。

    只有 http 客户端，不带任何模型依赖——服务端换成 GPU 机器时只改这个 URL。
    """

    name = "remote"

    def __init__(self, url: str, key: str = "", endpoint: str = "/api/v1/detect/cascade",
                 timeout_s: float = 3.0):
        self.url = url.rstrip("/")
        self.key = key
        self.endpoint = endpoint if endpoint.startswith("/") else "/" + endpoint
        self.timeout_s = timeout_s
        # 只判断"url 非空"是不够的：key 错、上游 403、端口没起，日志里长得一模一样
        # （实测踩过：sessions 里 ok=2 errors=0 看着正常，其实全是 403）。
        # 这里真打一次 /api/health，把"连不上"和"鉴权失败"分成两个 reason。
        self.available = bool(url)
        self.reason = "" if self.available else "未配置复核服务地址"
        if self.available:
            self._probe()

    def reprobe(self) -> bool:
        """重新探一次上游。给 /api/model-info 用：上游晚起时不必重启我们。"""
        if not self.url:
            return False
        self.available = True
        self._probe()
        return bool(self.available)

    def _probe(self, attempts: int = 4, delay: float = 1.5) -> None:
        """探上游 /api/health：区分"鉴权失败"和"连不上"，而不是都写 available。

        要重试：上游端口 LISTEN 不等于模型加载完（1.2GB 权重冷启 30~90 秒），
        只探一次会把"还在加载"误判成"连不上"，然后整个进程生命周期都缓存在
        available=False 上（实测踩过：20091 明明能用，model-info 却报拒绝连接）。
        """
        req = urllib.request.Request(self.url + "/api/health",
                                     headers={"X-API-Key": self.key})
        last = ""
        for i in range(max(1, attempts)):
            try:
                with urllib.request.urlopen(req, timeout=min(5.0, max(2.0, self.timeout_s))) as r:
                    r.read(2048)
                self.available = True
                self.reason = ""
                return
            except urllib.error.HTTPError as e:
                if e.code in (401, 403):
                    # 鉴权错是确定性错误，重试没有意义
                    self.available = False
                    self.reason = f"鉴权失败（HTTP {e.code}）：复核服务的 X-API-Key 不对"
                    return
                # 404/405 说明服务在、只是没提供 health，仍按可用处理
                self.available = True
                self.reason = ""
                return
            except Exception as e:  # noqa: BLE001
                last = f"{type(e).__name__}: {e}"
                if i < attempts - 1:
                    time.sleep(delay)
        self.available = False
        self.reason = f"连不上复核服务：{last}"

    def analyze(self, frames: list[bytes], meta: dict) -> RecheckOutcome:
        t0 = time.perf_counter()
        payload = {
            "frames": [base64.b64encode(f).decode("ascii") for f in frames],
            # 显式要级联：轻量层先看，重量层复核，最终结论由他们给
            "mode": "cascade",
        }
        body = json.dumps(payload).encode()
        req = urllib.request.Request(
            self.url + self.endpoint,
            data=body,
            headers={"Content-Type": "application/json", "X-API-Key": self.key},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:  # 4xx/5xx 也要把错误体带出来，别只留状态码
            text = ""
            try:
                text = e.read().decode("utf-8", "replace")[:200]
            except Exception:  # noqa: BLE001
                pass
            return RecheckOutcome(backend=self.name, frames=len(frames),
                                  latency_ms=(time.perf_counter() - t0) * 1000,
                                  note=f"复核服务 HTTP {e.code}: {text}")
        except Exception as e:  # noqa: BLE001
            return RecheckOutcome(backend=self.name, frames=len(frames),
                                  latency_ms=(time.perf_counter() - t0) * 1000,
                                  note=f"复核调用失败：{type(e).__name__}: {e}")

        try:
            obj = json.loads(raw)
        except Exception:  # noqa: BLE001
            return RecheckOutcome(backend=self.name, frames=len(frames),
                                  latency_ms=(time.perf_counter() - t0) * 1000,
                                  note="复核服务返回的不是 JSON")
        if obj.get("code") != 0:
            return RecheckOutcome(backend=self.name, frames=len(frames),
                                  latency_ms=(time.perf_counter() - t0) * 1000,
                                  note=f"复核服务报错 code={obj.get('code')} msg={obj.get('msg')}")

        data = obj.get("data") or {}
        stages = data.get("stages") or {}
        # 优先用重量层的分（他们的级联里重量层才是最终结论），没有再退回轻量层
        heavy = (stages.get("heavy") or {}).get("p_fake")
        light = (stages.get("light") or {}).get("p_fake")
        p = _clamp01(heavy if heavy is not None else light)
        verdict = str(data.get("final_verdict") or "uncertain").lower()
        if verdict not in ("ai", "human"):
            verdict = "uncertain"
        return RecheckOutcome(
            p_fake=p,
            verdict=verdict,
            backend=self.name,
            frames=len(frames),
            latency_ms=(time.perf_counter() - t0) * 1000,
            note=f"置信度 {data.get('confidence')}",
        )


# ---------------------------------------------------------------- 调度


@dataclass
class RecheckStats:
    runs: int = 0
    ok: int = 0  # 只有拿到有效 p_fake 才算 ok；鉴权失败/上游 5xx 记 invalid
    invalid: int = 0
    timeouts: int = 0
    errors: int = 0
    skipped_busy: int = 0
    latencies: deque = field(default_factory=lambda: deque(maxlen=50))

    def snapshot(self) -> dict:
        lat = sorted(self.latencies)
        p50 = lat[len(lat) // 2] if lat else None
        return {
            "runs": self.runs,
            "ok": self.ok,
            "invalid": self.invalid,
            "timeouts": self.timeouts,
            "errors": self.errors,
            "skipped_busy": self.skipped_busy,
            "latency_p50_ms": None if p50 is None else round(p50, 1),
        }


class Rechecker:
    """窗口聚合 + 单飞调度。feed() 必须在事件循环线程里调用。"""

    def __init__(
        self,
        backend: RecheckBackend,
        *,
        interval_s: float = 2.0,
        window_frames: int = 8,
        min_new_frames: int = 6,
        timeout_s: float = 3.0,
        fake_threshold: float = 0.85,
        escalate_grey: bool = True,
    ):
        self.backend = backend
        self.interval_s = max(0.2, float(interval_s))
        self.window_frames = max(1, int(window_frames))
        self.min_new_frames = max(1, int(min_new_frames))
        self.timeout_s = max(0.2, float(timeout_s))
        self.fake_threshold = float(fake_threshold)
        self.escalate_grey = bool(escalate_grey)

        self.stats = RecheckStats()
        self._buf: deque = deque(maxlen=self.window_frames * 3)
        self._since_last = 0
        self._task: asyncio.Task | None = None
        self._thread_alive = False
        self._last: RecheckOutcome | None = None
        self._last_at = 0.0
        self._last_start = 0.0
        self._grade = 0
        self._round_id = 0

    # ------------------------------------------------------------ 接入点

    def feed(self, jpeg: bytes, quality: dict | None = None) -> None:
        """每来一帧人脸图就喂一次；够窗口了就在后台起一次复核。

        `quality` 是服务端刚量出来的退化档位（见 degradation.py）。它会一路带到
        复核结论里：重度磨皮的画面，重模型也看不清高频证据，采信门槛要更严。
        """
        if not jpeg:
            return
        self._buf.append(jpeg)
        self._since_last += 1
        if isinstance(quality, dict):
            try:
                self._grade = int(quality.get("grade", 0))
            except (TypeError, ValueError):
                self._grade = 0
        self._maybe_start()

    def _maybe_start(self) -> None:
        if len(self._buf) < self.window_frames:
            return
        if self._since_last < self.min_new_frames:
            return
        now = time.time()
        # 频率闸：12fps 下 min_new_frames=6 就是每 0.5s 一次，对 CPU 上的重模型太密了
        if now - self._last_start < self.interval_s:
            return
        if self._task is not None and not self._task.done():
            self.stats.skipped_busy += 1
            return
        if self._thread_alive:
            # 上一轮已超时但线程还在跑：这时候再起一轮只会把它们叠起来
            self.stats.skipped_busy += 1
            return
        frames = list(self._buf)[-self.window_frames:]
        self._since_last = 0
        self._last_start = now
        self._task = asyncio.create_task(self._run(frames))

    async def _run(self, frames: list[bytes]) -> None:
        self.stats.runs += 1
        self._thread_alive = True
        grade = self._grade
        # 每跑一轮就是一个新轮次：融合层只允许同一轮次投一次票（见 fusion.VoteGate）
        self._round_id += 1
        rid = self._round_id
        meta = {"frames": len(frames), "at": time.time(), "grade": grade}
        try:
            outcome = await asyncio.wait_for(
                asyncio.to_thread(self._call, frames, meta), timeout=self.timeout_s
            )
        except asyncio.TimeoutError:
            self.stats.timeouts += 1
            self._last = RecheckOutcome(verdict="uncertain", backend=self.backend.name,
                                        frames=len(frames), note="复核超时，本次放弃",
                                        round_id=rid)
            self._last_at = time.time()
            return
        except Exception as e:  # noqa: BLE001
            self.stats.errors += 1
            self._last = RecheckOutcome(verdict="uncertain", backend=self.backend.name,
                                        frames=len(frames),
                                        note=f"复核异常：{type(e).__name__}: {e}",
                                        round_id=rid)
            self._last_at = time.time()
            return
        if grade >= 2:
            # 重模型看到的也是被磨过的画面，"找不到伪造痕迹"这句话在重度磨皮下更不可信
            outcome.note = (outcome.note + "；" if outcome.note else "") + "画面明显磨皮/降噪，复核可靠性下降"
        outcome.round_id = rid
        if outcome.p_fake is None:
            # 轮次跑完了但没有有效分数（鉴权失败、上游 5xx、拒绝判定）：
            # 这不算一次成功的复核，别拿它去投票，也别让 ok 计数说谎。
            self.stats.invalid += 1
        else:
            self.stats.ok += 1
            self.stats.latencies.append(outcome.latency_ms)
        self._last = outcome
        self._last_at = time.time()

    def _call(self, frames: list[bytes], meta: dict) -> RecheckOutcome:
        try:
            return self.backend.analyze(frames, meta)
        finally:
            # 无论超时与否，线程真正结束时才允许下一轮启动
            self._thread_alive = False

    # ------------------------------------------------------------ 结果

    def latest(self) -> dict | None:
        """最近一次复核结论（含年龄）。没有就返回 None，绝不返回"默认真人"。"""
        if self._last is None:
            return None
        d = self._last.to_dict()
        d["age_s"] = round(max(0.0, time.time() - self._last_at), 1)
        return d

    def should_escalate(self, fused_level: str) -> bool:
        """复核结论是否该把灰区升级成高危。

        只在"轻量通道拿不准"（grey/low）时采信复核的 ai 结论；反过来复核说 human
        时**不降级**——重模型判真人只说明"没找到伪造痕迹"，不能当清白证明。
        """
        if not self.escalate_grey or self._last is None:
            return False
        if fused_level not in ("grey", "low"):
            return False
        if self._last.verdict != "ai":
            return False
        # 退化联动：画面明显磨皮时，同样的 p_fake 说服力更弱，门槛相应抬高
        thr = self.fake_threshold + 0.10 if self._grade >= 2 else self.fake_threshold
        return self._last.p_fake is not None and self._last.p_fake >= thr

    def info(self) -> dict:
        return {
            "backend": self.backend.name,
            "available": bool(self.backend.available),
            "reason": self.backend.reason,
            "interval_s": self.interval_s,
            "window_frames": self.window_frames,
            "min_new_frames": self.min_new_frames,
            "timeout_s": self.timeout_s,
            "fake_threshold": self.fake_threshold,
            "escalate_grey": self.escalate_grey,
            "grade": self._grade,
            "stats": self.stats.snapshot(),
        }
