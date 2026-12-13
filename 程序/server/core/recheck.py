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
import os
import threading
import time
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from .latest_worker import LatestOnlyWorker

# 每轮抽几帧算频域特征：补丁之间高度相关，抽 4 帧足够稳，再多只是白花 CPU。
SPSL_SAMPLE = max(1, int(os.getenv("SHENYING_SPSL_FRAMES", "4")))
_SPSL_BASE: dict | None = None   # configs/spsl_baseline.json 的进程级缓存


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
    # 上游 429（并发上限 8）：**当丢批处理，不重试**。重试只会加深积压，
    # 那正是 rtt 从 2.8s 爬到 6s 的自我强化环（3号 2026-12-09 16:25 实测）。
    busy: bool = False
    # 批内分位数：上游一次回 8 帧的 per_frame 分数，取 p75 比取 max 稳得多。
    # 实测（392 批真人）批 p75 中位 0.167 / p99 0.710 / max 0.782，而单帧 max 能到 0.87——
    # 用 max 会在真人身上随机越线，用 p75 则 0 批越 0.80。
    p_batch: float | None = None
    # 频域证据轴的四个可解释统计量（SPSL 思路自研，见 server/core/spsl.py）。
    # 现在只记录、不参与打分：标定集还没到，任何"先验权重"都是编的。
    spsl: dict | None = None
    # 「整脸生成」频域轴（chan_hf / P1_hf_lf / lap_var）的判定，见 server/core/genlike.py。
    # **只做提示**：同链路压缩后该轴 AUC 只剩 0.506，不进融合、不改 level。
    gen_like: dict | None = None

    def to_dict(self) -> dict:
        return {
            "p_fake": None if self.p_fake is None else round(float(self.p_fake), 4),
            "p_batch": None if self.p_batch is None else round(float(self.p_batch), 4),
            "verdict": self.verdict,
            "backend": self.backend,
            "frames": self.frames,
            "latency_ms": round(self.latency_ms, 1),
            "note": self.note,
            "round_id": int(self.round_id),
            "spsl": self.spsl,
            "gen_like": self.gen_like,
        }


def _percentile(vals: list[float], q: float) -> float | None:
    """线性插值分位数（不引 numpy，和离线统计的口径保持一致）。"""
    xs = sorted(float(v) for v in vals if v is not None and v == v)
    if not xs:
        return None
    if len(xs) == 1:
        return xs[0]
    pos = (len(xs) - 1) * max(0.0, min(1.0, q))
    lo = int(pos)
    hi = min(lo + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


def _spsl_baseline() -> dict | None:
    """读 `configs/spsl_baseline.json`（由 `tools\\calibrate_spsl.py` 生成）。

    没有这个文件时返回 None —— 没有基线就不谈"偏离几个 σ"，免得拿通用数据集的
    均值去量一条完全不同的链路（会议压缩 + 摄像头降噪）。
    """
    global _SPSL_BASE
    if _SPSL_BASE is not None:
        return _SPSL_BASE or None
    try:
        import json
        from pathlib import Path

        # 本文件在 程序/server/core/ 下，父目录两级才是 程序/（configs 在那）。
        # 早先写成 parents[3] 指到了项目根，取不到 baseline 又静默返回 None，
        # 日志里只是"少了个 z"，很容易一直没发现。
        root = Path(__file__).resolve().parents[2]
        p = root / "configs" / "spsl_baseline.json"
        if not p.exists():
            _SPSL_BASE = {}
            return None
        d = json.loads(p.read_text(encoding="utf-8"))
        if not (d.get("mean") and d.get("std")):
            _SPSL_BASE = {}
            return None
        _SPSL_BASE = d
        return d
    except Exception:  # noqa: BLE001
        _SPSL_BASE = {}
        return None


def _spsl_block(frames: list[bytes]) -> dict | None:
    """对一批人脸补丁算频域四特征（取中位数），并给出相对真人基线的偏离度。

    为什么不进融合分数：`spsl.score()` 需要**真假两类**样本才能拟合，现在一条假样本
    都没有；拿真人单类数据硬拟合，只会把"清晰度"学成"真伪"（P1 在屏幕翻拍上
    低一个数量级，那是翻拍，不是 AI 合成）。所以这里只做两件事：
      1. 把四个可解释量留在复核日志里，将来直接拿来拟合，不必重跑；
      2. 有基线时顺带算 z 分数，让"画面明显比真人基线更平滑/更锐"当场可见——
         这是**证据质量**信息，不是定罪依据。
    """
    if not frames:
        return None
    try:
        import cv2  # 延迟导入：离线统计/单测环境不一定装
        import numpy as np

        from . import spsl
    except Exception:  # noqa: BLE001
        return None

    step = max(1, len(frames) // SPSL_SAMPLE)
    rows: list[dict] = []
    evs: list[dict] = []
    for blob in frames[::step][:SPSL_SAMPLE]:
        try:
            img = cv2.imdecode(np.frombuffer(blob, dtype=np.uint8), cv2.IMREAD_COLOR)
            if img is None:
                continue
            rows.append(spsl.features(img))
            # 整脸生成轴的三个量（chan_hf/hf_ratio/lap_var）：顺手多算一次 128×128 的
            # YCrCb FFT，约 1ms/帧。放这里是为了"同一批帧、同一时刻"取值，
            # 分开算会出现两块指纹对不上的情况。
            try:
                evs.append(spsl.evidence(img))
            except Exception:  # noqa: BLE001
                pass
        except Exception:  # noqa: BLE001
            continue
    if not rows:
        return None

    out: dict[str, float] = {}
    for name in spsl.FEATURE_NAMES:
        vals = [float(r[name]) for r in rows if name in r and r[name] == r[name]]
        if vals:
            out[name] = round(float(np.median(vals)), 4)
    for name in ("chan_hf", "hf_ratio", "lap_var"):
        vals = [float(e[name]) for e in evs if name in e and e[name] == e[name]]
        if vals:
            out[name] = round(float(np.median(vals)), 4)
    if not out:
        return None
    out["n"] = len(rows)  # type: ignore[assignment]

    base = _spsl_baseline()
    if base:
        try:
            z: dict[str, float] = {}
            for name, m, s in zip(base.get("features") or spsl.FEATURE_NAMES,
                                 base["mean"], base["std"]):
                if name in out:
                    z[name] = round((float(out[name]) - float(m)) / max(float(s), 1e-6), 2)
            if z:
                out["z"] = z  # type: ignore[assignment]
                out["baseline_n"] = int(base.get("n") or 0)  # type: ignore[assignment]
        except Exception:  # noqa: BLE001
            pass
    return out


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
        # 有人会把 SHENYING_RECHECK_URL 直接写成完整接口地址（带 /api/v1/detect/cascade），
        # 于是 self.url + self.endpoint 会拼成
        #   …/api/v1/detect/cascade/api/v1/detect/cascade
        # 上游回 404「接口不存在」、耗时只有 4ms —— 看着像"上游挂了"，其实是地址拼错。
        # 2026-12-03 在演示自检里踩到：界面一直「等待复核」，13 轮 0 成功。
        # 这里把重复的尾巴去掉，并留一行日志，免得下次又当成网络问题查半天。
        self._url_fixed = ""
        if self.endpoint and self.url.endswith(self.endpoint):
            stripped = self.url[: -len(self.endpoint)].rstrip("/")
            self._url_fixed = f"{self.url} → {stripped}（去掉重复的 endpoint）"
            self.url = stripped
        self.timeout_s = timeout_s
        # 页面轮询 reprobe 的节流（见 reprobe 的 docstring）
        self._REPROBE_GAP = 10.0
        self._last_reprobe = 0.0
        # 只判断"url 非空"是不够的：key 错、上游 403、端口没起，日志里长得一模一样
        # （实测踩过：sessions 里 ok=2 errors=0 看着正常，其实全是 403）。
        # 这里真打一次 /api/health，把"连不上"和"鉴权失败"分成两个 reason。
        self.available = bool(url)
        self.reason = "" if self.available else "未配置复核服务地址"
        if self._url_fixed:
            print(f"[recheck] 警告：地址里有重复的 endpoint，已自动纠正 {self._url_fixed}",
                  flush=True)
        if self.available:
            self._probe()

    def reprobe(self, force: bool = False) -> bool:
        """重新探一次上游。给 /api/model-info 用：上游晚起时不必重启我们。

        2026-12-13：这个方法是被**页面轮询**调的（「服务状态」胶囊、桌宠页「重测」），
        上游没起时它原来每次都会跑满 `_probe(attempts=4, delay=1.5)`（最坏 4×5s + 4.5s
        退避），实测 8019 上 `/api/model-info` 要 12.8 秒，页面就卡在"加载中"。
        现在两层保护：

        1. **只探 1 次、不退避**（轻探）。深度重试留给启动那一刻——那时上游可能还在
           加载 1.2GB 权重，值得等；页面轮询不值得。
        2. **10 秒内不重复探**（`_REPROBE_GAP`）。连不上时轮询再密也只打一次，
           上游一起来（<=10 秒内）下一次轮询自然就绿了。
        """
        if not self.url:
            return False
        now = time.monotonic()
        if (not force) and (now - self._last_reprobe) < self._REPROBE_GAP:
            return bool(self.available)
        self._last_reprobe = now
        self.available = True
        self._probe(attempts=1, delay=0.0)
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
            if e.code == 429:
                return RecheckOutcome(backend=self.name, frames=len(frames),
                                      latency_ms=(time.perf_counter() - t0) * 1000,
                                      busy=True,
                                      note=f"上游 429 并发上限，丢弃本批：{text}")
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
        heavy_stage = stages.get("heavy") or {}
        light_stage = stages.get("light") or {}
        heavy = heavy_stage.get("p_fake")
        light = light_stage.get("p_fake")
        p = _clamp01(heavy if heavy is not None else light)
        # 批内 p75：per_frame 才是"这一批里 8 帧各自的分"，p_fake 是他们自己聚合过的。
        per_frame = list(heavy_stage.get("per_frame") or []) + list(light_stage.get("per_frame") or [])
        p_batch = _percentile([x for x in (_clamp01(v) for v in per_frame) if x is not None], 0.75)
        # 高价批留痕（2026-12-03）：真人偶发被判 ai 时，只有逐帧分数能说清"是整批都高
        # 还是个别坏帧把 p75 顶上去"。只在超过告警中线时打，正常批次不刷屏。
        if p_batch is not None and float(p_batch) >= 0.60:
            print(
                f"[recheck] 高价批 p_batch={float(p_batch):.4f} p_fake={p} "
                + "per_frame=["
                + ", ".join("None" if v is None else f"{float(v):.4f}" for v in per_frame)
                + f"] verdict={data.get('final_verdict')} heavy={heavy} light={light}",
                flush=True,
            )
        verdict = str(data.get("final_verdict") or "uncertain").lower()
        if verdict not in ("ai", "human"):
            verdict = "uncertain"
        return RecheckOutcome(
            p_fake=p,
            p_batch=p_batch,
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
    timeouts: int = 0  # 已废弃：B-4 之后不再用 wait_for 掐线程，恒为 0（保留字段兼容旧看板）
    errors: int = 0
    skipped_busy: int = 0  # 已废弃：B-4 之后不再有"忙就跳过"，恒为 0
    dropped: int = 0  # 队列里被更新的一批顶掉（来不及跑）
    dropped_stale: int = 0  # 跑完了但会话已切换，结论作废
    slow: int = 0  # 超过 timeout_s 但仍采纳（慢轮不再是失败）
    # 2026-12-09 17:40（4号 按 2号 18:05 契约要求）：上游 2102「未检测到人脸」的次数。
    # 单独计数而不是并进 invalid：invalid 还含 401/5xx/拒绝判定，混在一起就分不清
    # "补丁被上游退回来了"和"服务端没配好"。判据与 recheck_dump.is_face_miss 一致（只认 2102 与那句原话）。
    no_face_2102: int = 0
    # 2号 18:02：「补丁里根本没人脸」和「有人脸但上游认不出」是不同成因，要分开记。
    # 他的判据很硬：补丁短边 <200px 时，人脸在这块里塞不下（我们的判定闸门本来也卡 200），
    # 这种 2102 直接就是"没人脸"，不必等上游；>=200 又报 2102 才值得怀疑框错位/朝向。
    # 它是 `no_face_2102` 的**子集**，不改变总量语义（老看板照旧读 no_face_2102）。
    no_face_2102_tiny: int = 0
    # 2026-12-12 19:15（2号 第六轮报告追的）：页面把"画面被磨皮"和"补丁里没人脸"
    # 塌成同一个 `patch_no_face`，用户只看到「证据不足」却说不出是哪一类。这两个计数
    # 就是为了把它们拆开：
    #   degraded_rounds  —— 这一轮送检的画面被量成重度压缩/磨皮（grade>=2），
    #                      上游据此拒给分，或者我们抬高了采信门槛；
    #   upstream_timeout —— 没拿到分数、原因是超时/连接失败（既不是 2102，也不是 5xx）。
    degraded_rounds: int = 0
    upstream_timeout: int = 0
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
            "dropped": self.dropped,
            "dropped_stale": self.dropped_stale,
            "slow": self.slow,
            "no_face_2102": self.no_face_2102,
            "no_face_2102_tiny": self.no_face_2102_tiny,
            "degraded_rounds": self.degraded_rounds,
            "upstream_timeout": self.upstream_timeout,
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
        relax_degraded: bool = False,
    ):
        self.backend = backend
        self.interval_s = max(0.2, float(interval_s))
        self.window_frames = max(1, int(window_frames))
        self.min_new_frames = max(1, int(min_new_frames))
        self.timeout_s = max(0.2, float(timeout_s))
        self.fake_threshold = float(fake_threshold)
        self.escalate_grey = bool(escalate_grey)
        # 2号 19:15 第 2 条：「放宽一档」开关。默认 False —— 报告结论照旧
        # （重度磨皮下把采信门槛抬 0.10）；演示素材本身是强磨皮的 AI 视频，
        # 需要时由 2号 打开，让这批分数仍能参与晋级。
        self.relax_degraded = bool(relax_degraded)

        self.stats = RecheckStats()
        self._buf: deque = deque(maxlen=self.window_frames * 3)
        self._since_last = 0
        self._last: RecheckOutcome | None = None
        self._last_at = 0.0
        self._last_start = 0.0
        self._grade = 0
        # 这一批补丁的短边（来自 session 的 degradation 量测），只用于 2102 归因：
        # <200px 时报"未检测到人脸"属正常，>=200px 才值得怀疑框错位/朝向。
        self._patch_px = 0
        self._round_id = 0
        self._session_id = ""
        # B-4：常驻线程 + 容量 1 的队列。主链路只 put_nowait，不等上游。
        self._worker = LatestOnlyWorker("recheck", self._analyze, self._on_result)
        self._started = False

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
            # 2号 18:02：留一个"这一批补丁多大"的证据，供 2102 归因分叉用
            # （<200px 的补丁塞不下人脸，报 2102 属正常；>=200px 才可疑）。
            try:
                self._patch_px = int(quality.get("face_px") or 0)
            except (TypeError, ValueError):
                self._patch_px = 0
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
        frames = list(self._buf)[-self.window_frames:]
        self._since_last = 0
        self._last_start = now
        self._round_id += 1
        rid = self._round_id
        # 频域四特征描述的是"输入长什么样"，与上游给什么结论无关，所以先算再交出去：
        # 这样即使这一轮上游报错，日志里仍有这一批画面的频域指纹可复盘。
        # 补丁在我们手里，4 帧 × 128×128 FFT ≈ 4ms，直接算，不进线程池。
        spsl_now, gen_now = self._fingerprint(rid, frames)
        job = {
            "rid": rid,
            "frames": frames,
            "meta": {"frames": len(frames), "at": now, "grade": self._grade,
                     "patch_px": self._patch_px},
            "session_id": self._session_id,
            "spsl": spsl_now,
            "gen_like": gen_now,
        }
        if not self._started:
            try:
                self._worker.start(asyncio.get_running_loop())
            except RuntimeError:  # 不在事件循环里（单测直接调 feed）
                self._worker.start()
            self._started = True
        # 非阻塞：队列满时由 worker 丢掉最旧一批并记 dropped。
        # 这一步永远不会等上游，所以 12fps 的主链路不会被慢推理拖住。
        self._worker.submit(job)
        # worker 自己才是"丢了几批"的唯一事实来源（它可能在我们不提交的间隙也丢），
        # 这里每次同步一次，避免两处计数各说各话。
        self.stats.dropped = self._worker.dropped

    def _fingerprint(self, rid: int, frames: list[bytes]) -> tuple[dict | None, dict | None]:
        spsl_now: dict | None = None
        gen_now: dict | None = None
        try:
            spsl_now = _spsl_block(frames)
        except Exception:  # noqa: BLE001
            spsl_now = None
        if spsl_now:
            # 「整脸生成」提示：用同一批帧的三个量判一次，只进日志与回包，不进分数。
            try:
                from . import genlike

                gen_now = genlike.evaluate({
                    "chan_hf": spsl_now.get("chan_hf"),
                    "P1_hf_lf": spsl_now.get("P1_hf_lf"),
                    "lap_var": spsl_now.get("lap_var"),
                })
            except Exception:  # noqa: BLE001
                gen_now = None
            if gen_now:
                print(f"[genlike] 轮次 {rid} state={gen_now.get('state')} "
                      f"chan_hf={gen_now.get('chan_hf')} lap_var={gen_now.get('lap_var')} "
                      f"p1={gen_now.get('p1_hf_lf')} ← {gen_now.get('reason')}", flush=True)
            z = spsl_now.get("z") or {}
            z_txt = ""
            if z:
                # 只把最能说明问题的两个 σ 打在行尾：P1 反映高频（翻拍/强降噪会掉），
                # P4 反映块效应（二次编码会升）。打四个会把行撑到看不清。
                z_txt = (f" | z(P1)={z.get('P1_hf_lf')} z(P4)={z.get('P4_blockiness')}"
                         f" vs 真人基线 n={spsl_now.get('baseline_n')}")
            print(
                f"[spsl] 轮次 {rid} 抽 {int(spsl_now.get('n', 0))} 帧 "
                f"P1_hf_lf={spsl_now.get('P1_hf_lf')} P2_phase_grad={spsl_now.get('P2_phase_grad')} "
                f"P3_checker={spsl_now.get('P3_checker')} P4_blockiness={spsl_now.get('P4_blockiness')}"
                f"{z_txt}",
                flush=True,
            )
        return spsl_now, gen_now

    def _analyze(self, job: dict) -> RecheckOutcome:
        """在 worker 线程里跑：只有这一行会等上游，且**没有超时**。

        超时在这里没有意义——掐掉的只是 await，线程还在跑。真正的选择是
        "要么拿这个结论（慢），要么丢下一批（不慢）"，后者由容量 1 的队列完成。
        """
        return self.backend.analyze(job["frames"], job["meta"])

    def _on_result(self, job: dict, outcome: RecheckOutcome | None, error: BaseException | None,
                   elapsed: float) -> None:
        """回到事件循环线程：统计、日志、采纳结论。"""
        rid = int(job["rid"])
        spsl_now = job.get("spsl")
        gen_now = job.get("gen_like")
        if job.get("session_id") != self._session_id:
            # 会话已经换了（客户端断线重连/换了目标窗口）：这条结论属于上一段画面
            self.stats.dropped_stale += 1
            print(f"[recheck] 轮次 {rid} 丢弃 {elapsed:.2f}s：会话已切换，结论作废", flush=True)
            return
        self.stats.runs += 1
        if error is not None:
            self.stats.errors += 1
            print(f"[recheck] 轮次 {rid} 异常 {elapsed:.2f}s"
                  f"：{type(error).__name__}: {error}", flush=True)
            self._last = RecheckOutcome(verdict="uncertain", backend=self.backend.name,
                                        frames=len(job["frames"]),
                                        note=f"复核异常：{type(error).__name__}: {error}",
                                        round_id=rid, spsl=spsl_now, gen_like=gen_now)
            self._last_at = time.time()
            return
        if outcome is None:  # pragma: no cover - 正常路径不会
            return
        # 注意：`slow` 的语义是"超过预算但还是拿到了结论"。
        # 后端自己吞掉 urllib 超时的那条路径会返回"无分数 + note=TimeoutError"，
        # 它既 slow 又没结论——不能记成 slow，否则日志会出现自相矛盾的
        # "慢轮…仍采纳结论"紧跟"无效…复核调用失败"。真机 10 分钟实测 18/79
        # 轮都是这种"超时无结论"，全部落在 invalid 上。
        if outcome.busy:
            # 429：不计 invalid（那不是"这条链坏了"），记 dropped 并放过这一轮
            self.stats.dropped += 1
            print(f"[recheck] 轮次 {rid} 上游 429 并发上限，丢弃本批（{elapsed:.2f}s）", flush=True)
            return
        has_score = outcome.p_fake is not None
        if elapsed > self.timeout_s:
            if has_score:
                self.stats.slow += 1
                print(f"[recheck] 轮次 {rid} 慢轮 {elapsed:.2f}s（预算 {self.timeout_s:.1f}s，"
                      f"仍采纳结论）", flush=True)
            else:
                print(f"[recheck] 轮次 {rid} 超时未取到结论 {elapsed:.2f}s"
                      f"（预算 {self.timeout_s:.1f}s）", flush=True)
        if self._grade >= 2:
            # 重模型看到的也是被磨过的画面，"找不到伪造痕迹"这句话在重度磨皮下更不可信
            outcome.note = (outcome.note + "；" if outcome.note else "") + "画面明显磨皮/降噪，复核可靠性下降"
            self.stats.degraded_rounds += 1
        outcome.round_id = rid
        outcome.spsl = spsl_now
        outcome.gen_like = gen_now
        if outcome.p_fake is None:
            # 轮次跑完了但没有有效分数（鉴权失败、上游 5xx、拒绝判定）：
            # 这不算一次成功的复核，别拿它去投票，也别让 ok 计数说谎。
            self.stats.invalid += 1
            # 单独把"上游 2102 未检测到人脸"摘出来计数（判据与 recheck_dump.is_face_miss 同源，
            # 免得两个地方各认一套）。超时/401/5xx 不算，它们是另一类原因。
            try:
                from .recheck_dump import is_face_miss

                if is_face_miss(outcome):
                    self.stats.no_face_2102 += 1
                    # 2号 18:02：补丁短边 <200px 时报 2102 属"这块里本来就塞不下人脸"，
                    # 与"有脸但上游认不出"分开计，复盘时不用再翻 dump 才知道是哪一种。
                    # 它是 no_face_2102 的子集，不改变总量语义。
                    if int((job.get("meta") or {}).get("patch_px") or 0) < 200:
                        self.stats.no_face_2102_tiny += 1
            except Exception:  # noqa: BLE001 - 计数失败不影响主链路
                pass
            # 2号 19:15：无效票要能分出"超时"和"没脸"——处置动作相反：
            # 超时等下一轮就有，没脸要用户换窗口/把脸摆正。判据不做成"猜"：
            # 上游 note 里带 timeout 的（后端吞掉 urllib 超时那条路），或者
            # 这一轮墙钟已经超过预算且没分，都算超时。
            try:
                from .recheck_dump import is_face_miss as _ifm

                _missed = bool(_ifm(outcome))
            except Exception:  # noqa: BLE001 - 归因失败不影响主链路
                _missed = False
            if not _missed and ("timeout" in (outcome.note or "").lower()
                                or elapsed > self.timeout_s):
                self.stats.upstream_timeout += 1
            print(f"[recheck] 轮次 {rid} 无效 {elapsed:.2f}s"
                  f"（上游 {outcome.latency_ms:.0f}ms）{outcome.note or ''}", flush=True)
            # 「2102 未检测到人脸」是最难归因的一类：可能补丁里真没脸、脸横着，
            # 也可能有脸但框错位。光看日志分不出来，所以把原始补丁落盘，由
            # recheck_dump 自己再检一次脸并给出 A/B/C 归因。
            try:
                from .recheck_dump import maybe_dump

                maybe_dump(job, outcome, elapsed)
            except Exception:  # noqa: BLE001 - 落盘失败绝不能影响主链路
                pass
        else:
            self.stats.ok += 1
            self.stats.latencies.append(outcome.latency_ms)
            print(f"[recheck] 轮次 {rid} 完成 {elapsed:.2f}s"
                  f"（上游 {outcome.latency_ms:.0f}ms, p={outcome.p_fake:.3f},"
                  f" 帧 {len(job['frames'])}）", flush=True)
        self._last = outcome
        self._last_at = time.time()

    def set_session(self, session_id: str) -> None:
        """切换会话时调用：之后到达的旧会话结论会被丢弃（见 _on_result）。"""
        self._session_id = str(session_id or "")

    def stop(self) -> None:
        self._worker.stop()
        self._started = False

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
        thr = (self.fake_threshold if (self._grade < 2 or self.relax_degraded)
               else self.fake_threshold + 0.10)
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
            "relax_degraded": self.relax_degraded,
            "grade": self._grade,
            "stats": self.stats.snapshot(),
        }
