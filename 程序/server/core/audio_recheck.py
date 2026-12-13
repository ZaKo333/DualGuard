"""音频复核器：把人声片段低频送进 tropa（上游 /api/v1/detect/voice）。

设计与人脸复核器（`server/core/recheck.py`）对齐，但参数不同，原因是模型不同：

    人脸 GenD：8 帧一批、单批 0.8~1.8s（热态），4.04s 没有要求
    tropa    ：**固定 64600 样本 = 4.04s** 一个窗口，单次 1.5~5.5s

因此这里：
    * 环形缓冲 4.04s（多留一点余量给"刚说完话"的那段）；
    * 先做一遍轻量 VAD（20ms 帧能量 + 相对门限），静音块**不做推理**——
      模型对静音会返回 uncertain，白花 5 秒 CPU；
    * 推理放线程 + `asyncio.wait_for`，超时即弃；单飞，不排队；
    * 结果按 `stale_s` 过期，过期就返回 None（不拿旧结论冒充此刻）。

关于 VAD：这里没用 Silero-VAD。本机是离线/半离线环境，Silero 需要现拉模型，
而会议场景的静音是"数字静音或极低底噪"，能量判据足够。接口留了 `set_vad()`，
将来换成 Silero 只需要实现 `(pcm_int16) -> (voiced_ratio, dbfs)` 一个函数。
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import time
import urllib.error
import urllib.request
import wave
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

import numpy as np

from .latest_worker import LatestOnlyWorker

SR = 16000
MODEL_WINDOW_SAMPLES = 64600   # tropa 写死的输入长度（4.04s @16k）


# --------------------------------------------------------------------- 工具

def wav_bytes(pcm: np.ndarray, sr: int = SR) -> bytes:
    """把 int16 单声道 PCM 包成 WAV。

    上游接口收"任意容器"（内部用 PyAV 解码），WAV 是最省事的一种：
    不用 ffmpeg、不用编码器，44 字节头 + 原始样本。
    """
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(int(sr))
        w.writeframes(pcm.astype("<i2").tobytes())
    return buf.getvalue()


def _normalize_gain(pcm: np.ndarray, target_dbfs: float = -6.0) -> np.ndarray:
    """把窗内峰值拉到目标电平（只放大、不削顶）。

    为什么必须做：会议回环的实际电平常常只有 -50~-70 dBFS（混音器里那一路本来就只有
    0.2 的增益，用户靠显示器旋钮补）。同一段真人说话的录音，-18 dBFS 送上去 tropa 给
    0.017（human），-75 dBFS 送上去却给 0.819（ai）——低电平把有效字长压进噪声，
    模型看到的信噪比塌了，分就飘。归一化不改内容，只是把电平抬回模型熟悉的量级。
    """
    if pcm.size == 0:
        return pcm
    peak = float(np.max(np.abs(pcm.astype(np.float32)))) / 32768.0
    if peak <= 1e-6:
        return pcm
    cur_db = 20.0 * np.log10(peak)
    if cur_db >= target_dbfs - 1.0:
        return pcm                                     # 已经够响，别再抬（会削顶）
    gain = min(10.0 ** ((target_dbfs - cur_db) / 20.0), 40.0)
    out = pcm.astype(np.float32) * gain
    return np.clip(out, -32768, 32767).astype(np.int16)


def voiced_stats(pcm: np.ndarray, sr: int = SR, frame_ms: int = 20) -> tuple[float, float]:
    """返回 (发声帧占比, 峰值 dBFS)。纯能量判据。"""
    if pcm.size == 0:
        return 0.0, -120.0
    n = max(1, int(sr * frame_ms / 1000))
    usable = (pcm.size // n) * n
    if usable < n:
        return 0.0, -120.0
    frames = pcm[:usable].reshape(-1, n).astype(np.float32) / 32768.0
    rms = np.sqrt(np.mean(frames * frames, axis=1) + 1e-12)
    db = 20.0 * np.log10(np.maximum(rms, 1e-9))
    # 绝对门限 + 相对门限取低的那个：会议里对方音量常常只有 -50 dBFS 上下，
    # 固定 -30 会把正常说话当静音（客户端静音门控也踩过同一个坑）
    thr = min(-45.0, float(np.percentile(db, 60)) - 10.0)
    return float(np.mean(db > thr)), float(np.max(db))


# --------------------------------------------------------------------- 结果

@dataclass
class AudioOutcome:
    p_fake: float | None = None
    verdict: str = "uncertain"          # ai | human | uncertain
    backend: str = ""
    seconds: float = 0.0
    windows: int = 0
    latency_ms: float = 0.0
    note: str = ""
    round_id: int = 0                   # 单调递增轮次号，融合层靠它去重

    def to_dict(self) -> dict:
        return {
            "p_fake": None if self.p_fake is None else round(float(self.p_fake), 4),
            "verdict": self.verdict,
            "backend": self.backend,
            "seconds": round(float(self.seconds), 2),
            "windows": int(self.windows),
            "latency_ms": round(float(self.latency_ms), 1),
            "note": self.note,
            "round_id": int(self.round_id),
        }


@dataclass
class AudioRecheckStats:
    runs: int = 0
    ok: int = 0       # 只有拿到有效 p_fake 才算 ok
    invalid: int = 0  # HTTP 通了但没有结论（403/5xx/code!=0/无可判定窗口）
    timeouts: int = 0  # 已废弃：B-4 之后不再掐线程，恒为 0（保留字段兼容旧看板）
    errors: int = 0
    skipped_busy: int = 0  # 已废弃：B-4 之后不再有"忙就跳过"，恒为 0
    dropped: int = 0       # 队列里被更新的一批顶掉
    dropped_stale: int = 0  # 跑完了但会话已切换
    slow: int = 0          # 超过 timeout_s 但仍采纳
    silent_skips: int = 0
    direct_runs: int = 0     # A 路径（单句直判）真正送出去的句数
    direct_skipped: int = 0  # 单句太轻（静音/发声占比不够），没送
    direct_short: int = 0    # 单句短于 direct_short_s，按策略跳过直判
    p50_ms: float = 0.0
    direct_p50_ms: float = 0.0   # A 路径的"句末→结论"（含补零到 4.04s 的那段，就是用户体感）
    _lat: list = field(default_factory=list)
    _dlat: list = field(default_factory=list)

    # 口径（2号 2026-12-09 17:31 要求写清，字段名不改）：
    # `latency_ms` 只包 `_post()` 那一次 HTTP 调用（`t0` 紧贴请求发出），
    # **不含**攒窗（`window_s`）与排队等上游的时间。所以：
    #   - 3号 空载测到 26ms、线上 p50 3754ms，差的是"同一进程里 cascade 复核在排队"；
    #   - 这个数**不能**当"端到端语音延迟"用，端到端要另算 攒窗 + 排队 + 推理。
    def push(self, ms: float) -> None:
        self._lat.append(float(ms))
        self._lat = self._lat[-40:]
        if self._lat:
            self.p50_ms = round(float(np.percentile(self._lat, 50)), 1)

    def push_direct(self, ms: float) -> None:
        """A 路径单独记一份：混进 `push()` 会把周期轮的 p50 一起改掉，
        而这两条路径的延迟差的正是"等不等 12 秒周期"那一段。"""
        self._dlat.append(float(ms))
        self._dlat = self._dlat[-40:]
        if self._dlat:
            self.direct_p50_ms = round(float(np.percentile(self._dlat, 50)), 1)

    def snapshot(self) -> dict:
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
            "silent_skips": self.silent_skips,
            "direct_runs": self.direct_runs,
            "direct_skipped": self.direct_skipped,
            "direct_short": self.direct_short,
            "direct_p50_ms": self.direct_p50_ms,
            "p50_ms": self.p50_ms,
        }


# ------------------------------------------------------------------- 后端

class AudioRecheckBackend(ABC):
    name = "none"

    @property
    def available(self) -> bool:
        return False

    @property
    def reason(self) -> str:
        return "未配置"

    @abstractmethod
    def analyze(self, pcm16: bytes, sr: int = SR) -> AudioOutcome:
        ...


class NullAudioRecheck(AudioRecheckBackend):
    name = "off"

    def __init__(self, reason: str = "音频复核器未接入"):
        self._reason = reason

    @property
    def reason(self) -> str:
        return self._reason

    def analyze(self, pcm16: bytes, sr: int = SR) -> AudioOutcome:
        return AudioOutcome(backend=self.name, note=self._reason)


class RemoteAudioRecheck(AudioRecheckBackend):
    """上游 rh-ai-detector 的 `/api/v1/detect/voice`。

    响应形如 `{code, msg, data:{final_verdict, confidence, stages:{voice_light,voice_heavy},
    audio:{usable_windows,...}, total_elapsed_ms}}`。取分顺序：重量级 p_fake → 轻量 p_fake_max。
    """

    name = "remote"

    def __init__(self, url: str, key: str = "", endpoint: str = "/api/v1/detect/voice",
                 timeout_s: float = 15.0):
        self.url = (url or "").rstrip("/")
        self.key = key or ""
        self.endpoint = endpoint or "/api/v1/detect/voice"
        # 同 recheck.py：有人把 SHENYING_AUDIO_RECHECK_URL 写成完整接口地址时会拼重，
        # 上游回 404「接口不存在」且只用 4ms，看着像服务没起。这里去掉重复尾巴。
        if self.endpoint and self.url.endswith(self.endpoint):
            fixed = self.url[: -len(self.endpoint)].rstrip("/")
            print(f"[audio_recheck] 警告：地址里有重复的 endpoint，已自动纠正 "
                  f"{self.url} → {fixed}", flush=True)
            self.url = fixed
        self.timeout_s = float(timeout_s)
        self._last_error = ""

    @property
    def available(self) -> bool:
        return bool(self.url)

    @property
    def reason(self) -> str:
        if not self.url:
            return "未配置 url"
        return self._last_error or f"{self.url}{self.endpoint}"

    def _post(self, audio_b64: str) -> dict:
        body = json.dumps({"audio": audio_b64}).encode("utf-8")
        req = urllib.request.Request(
            self.url + self.endpoint, data=body, method="POST",
            headers={"Content-Type": "application/json"},
        )
        if self.key:
            req.add_header("X-API-Key", self.key)
        with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))

    def analyze(self, pcm16: bytes, sr: int = SR) -> AudioOutcome:
        arr = np.frombuffer(pcm16, dtype="<i2")
        return self.analyze_container(wav_bytes(arr, sr), seconds=arr.size / float(sr))

    def analyze_container(self, data: bytes, seconds: float = 0.0) -> AudioOutcome:
        """直接送一段容器字节（测试用 flac/wav 时不必先解码）。"""
        t0 = time.perf_counter()
        try:
            resp = self._post(base64.b64encode(data).decode("ascii"))
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode("utf-8", "replace")[:200]
            except Exception:  # noqa: BLE001
                pass
            self._last_error = f"HTTP {e.code}: {detail}"
            return AudioOutcome(backend=self.name, seconds=seconds,
                                latency_ms=(time.perf_counter() - t0) * 1000,
                                note=f"音频复核请求失败 {self._last_error}")
        except Exception as e:  # noqa: BLE001
            self._last_error = f"{type(e).__name__}: {e}"
            return AudioOutcome(backend=self.name, seconds=seconds,
                                latency_ms=(time.perf_counter() - t0) * 1000,
                                note=f"音频复核请求失败 {self._last_error}")

        if resp.get("code") not in (0, None):
            self._last_error = f"code={resp.get('code')} {resp.get('msg')}"
            return AudioOutcome(backend=self.name, seconds=seconds,
                                latency_ms=(time.perf_counter() - t0) * 1000,
                                note=f"音频复核返回错误 {self._last_error}")

        data_obj = resp.get("data") or resp
        stages = data_obj.get("stages") or {}
        heavy = (stages.get("voice_heavy") or {}).get("p_fake")
        light_obj = stages.get("voice_light") or {}
        light = light_obj.get("p_fake_max")
        if light is None:
            light = light_obj.get("p_fake")
        p = heavy if heavy is not None else light
        verdict = str(data_obj.get("final_verdict") or "uncertain").lower()
        audio_meta = data_obj.get("audio") or {}
        windows = int(audio_meta.get("usable_windows") or 0)
        elapsed = float(data_obj.get("total_elapsed_ms") or (time.perf_counter() - t0) * 1000)

        if p is None:
            note = "无可用的语音片段，未给出结论"
        else:
            note = f"{verdict} · 可用窗口 {windows}"
        return AudioOutcome(
            p_fake=None if p is None else float(p),
            verdict=verdict if p is not None else "uncertain",
            backend=self.name,
            seconds=seconds,
            windows=windows,
            latency_ms=elapsed,
            note=note,
        )


# ----------------------------------------------------------------- 复核器

class AudioRechecker:
    """单飞、不挡主链路、超时即弃——三条硬规则同人脸复核器。"""

    def __init__(self, backend: AudioRecheckBackend, *, window_s: float = 4.04,
                 interval_s: float = 6.0, min_new_s: float = 2.0, timeout_s: float = 15.0,
                 min_voiced: float = 0.12, stale_s: float = 15.0, max_buffer_s: float = 9.0,
                 silence_floor_dbfs: float = -55.0, hold_s: float = 5.0,
                 direct: bool = False, direct_short_s: float = 2.5):
        self.backend = backend
        self.window_s = float(window_s)
        self.interval_s = float(interval_s)
        self.min_new_s = float(min_new_s)
        self.timeout_s = float(timeout_s)
        self.min_voiced = float(min_voiced)
        self.stale_s = float(stale_s)
        self.silence_floor_dbfs = float(silence_floor_dbfs)

        self.window_samples = int(SR * self.window_s)
        self.max_samples = int(SR * max_buffer_s)
        self._buf = np.zeros(0, dtype=np.int16)
        self._since_last = 0
        self._last_start = 0.0
        self._latest: dict | None = None
        self._round_id = 0
        self._session_id = ""
        # B-4：与 face recheck 同一套调度——常驻线程 + 容量 1 的队列。
        # 原来用 wait_for(to_thread(...)) 掐 await，线程却杀不掉，于是"超时"变成"堆积"。
        self._worker = LatestOnlyWorker("audio", self._analyze, self._on_result)
        self._started = False
        # 最后一次收到 PCM 的时间。会议里对方闭嘴后客户端会按静音门控停发，但缓冲区里
        # 还留着几十秒前的说话声——不复位就会每 6 秒拿同一段旧音频重算一次，界面上于是
        # 出现"−240 dBFS 却 p=0.99"（实测踩到，别再靠 stale_s 兜底：它只管结果新旧，
        # 不管"输入是不是还在更新"）。
        self._last_recv = 0.0
        self.hold_s = float(hold_s)
        # A 路径（12-13，2号 21:45 定案）：一句说完就把**这一句**送上游，不等周期、
        # 不拿"最后 4.04s"去蹭上一句。周期聚合与句长天生不匹配——7.39s 的整段
        # 直调 p=0.9987，被我们切成的三个窗口却只有 0.54/0.79/0.84（3号 实测）。
        self.direct = bool(direct)
        self.direct_short_s = float(direct_short_s)
        self.stats = AudioRecheckStats()

    # ------------------------------------------------------------ 输入
    def feed(self, pcm16: bytes) -> None:
        if not pcm16:
            return
        arr = np.frombuffer(pcm16, dtype="<i2")
        if arr.size == 0:
            return
        self._buf = np.concatenate([self._buf, arr])[-self.max_samples:]
        self._since_last += arr.size
        self._last_recv = time.time()

    def feed_utterance(self, pcm16: bytes) -> bool:
        """A 路径：把「刚说完的这一句」直接送一批，不等周期。

        窗口以句尾为右界：
          - 句子比 4.04s 长 → 只取最后 4.04s（最新的话才是"这一句"）；
          - 比 4.04s 短 → **前面补静音**，让这句贴着窗口右沿。

        为什么必须补到 4.04s：tropa 的输入长度写死 64600 样本。实测
        （`out/_probe_voice_raw3.py`）2.0s 的单句直接送，上游 `usable_windows=0`、
        重模型整个不跑，只回 `uncertain`；补零到 4.04s 后重模型照跑，p=0.9987
        一点没被稀释。短句不补零等于白送一趟。
        """
        if not self.direct or self.backend is None or not self.backend.available:
            return False
        if not pcm16:
            return False
        arr = np.frombuffer(pcm16, dtype="<i2")
        if arr.size == 0:
            return False
        if arr.size < int(self.direct_short_s * SR):
            # 3号 12-13 实测定案：<2.5s 的短句不直判——真人 1.5s 短句会误报 3/12、
            # 2.0s 仍有 0.558 尾巴，2.5s 全过 0/12；合成句 ≥1.5s 全都 ≥0.998，不受影响。
            # 更短的碎片（VAD 把「请…把…卡号…」切碎）走「与下一句拼接」，别硬判。
            self.stats.direct_short += 1
            return False
        speech = arr[-self.window_samples:]
        ratio, db = voiced_stats(speech)
        if db < self.silence_floor_dbfs or ratio < self.min_voiced:
            # 直判的单句更要卡绝对地板：一秒钟的呼吸声送上去，上游会给一个高分。
            self.stats.direct_skipped += 1
            return False
        chunk = speech.astype(np.int16, copy=True)
        if chunk.size < self.window_samples:
            pad = np.zeros(self.window_samples - chunk.size, dtype=np.int16)
            chunk = np.concatenate([pad, chunk])
        ev = None
        try:
            from . import audio_evidence as _ae

            ev = _ae.classify(_ae.features(_normalize_gain(chunk)))
        except Exception:  # noqa: BLE001
            ev = None
        self._round_id += 1
        rid = self._round_id
        job = {"rid": rid, "chunk": chunk, "evidence": ev,
               "session_id": self._session_id, "direct": True}
        if not self._started:
            try:
                self._worker.start(asyncio.get_running_loop())
            except RuntimeError:
                self._worker.start()
            self._started = True
        self._worker.submit(job)
        self.stats.direct_runs += 1
        self.stats.dropped = self._worker.dropped
        return True

    def _stale_input(self, now: float | None = None) -> bool:
        """输入已经断流（静音门控在起作用）——此刻的"分数"是拿旧音频算的，不能当证据。"""
        if not self._last_recv:
            return True
        return (now or time.time()) - self._last_recv > self.hold_s

    @property
    def buffered_s(self) -> float:
        return round(self._buf.size / float(SR), 2)

    def voiced(self) -> tuple[float, float]:
        chunk = self._buf[-self.window_samples:]
        return voiced_stats(chunk)

    # ------------------------------------------------------------ 触发
    def maybe_start(self) -> bool:
        if self.backend is None or not self.backend.available:
            return False
        # 直判模式下周期触发整体关掉：一句一个结论，再叠一层 12 秒聚合只会
        # 重复出警报（`_verdict` 的气泡去重挡得住气泡，挡不住"两条不同来源的结论"）。
        if self.direct:
            return False
        if self._stale_input():
            return False                                   # 没在收新音频，别拿旧缓冲重算
        if self._buf.size < int(self.window_samples * 0.85):
            return False                                   # 不满 3.4s，模型也只会补零
        if self._since_last < int(self.min_new_s * SR):
            return False
        now = time.time()
        if now - self._last_start < self.interval_s:
            return False
        ratio, db = self.voiced()
        # 相对门限之外还要一条绝对地板：整段只有 -78dBFS 的底噪时，"相对门限"
        # 会把噪声全判成发声（p60-10 比噪声还低），tropa 在纯噪声上会给出 ai 0.97
        # ——真机就这么误报过一次。声音小到听不见，就没有判断依据，直接跳过。
        if db < self.silence_floor_dbfs:
            self.stats.silent_skips += 1
            self._since_last = 0
            return False
        if ratio < self.min_voiced:
            self.stats.silent_skips += 1
            self._since_last = 0                            # 静音段不值得攒
            return False

        chunk = self._buf[-self.window_samples:].copy()
        self._since_last = 0
        self._last_start = now
        self._round_id += 1
        rid = self._round_id
        # 证据轴在提交之前算：它描述的是"这段音频长什么样"，与上游结论无关，
        # 上游报错时也应该留在这轮日志里（同 SPSL 的理由）。20ms 级，主线程算得起。
        ev = None
        try:
            from . import audio_evidence as _ae

            ev = _ae.classify(_ae.features(_normalize_gain(chunk)))
        except Exception:  # noqa: BLE001
            ev = None
        job = {"rid": rid, "chunk": chunk, "evidence": ev, "session_id": self._session_id}
        if not self._started:
            try:
                self._worker.start(asyncio.get_running_loop())
            except RuntimeError:
                self._worker.start()
            self._started = True
        self._worker.submit(job)
        # 丢弃数只有 worker 知道（它也在我们不提交的间隙丢），每次同步一次
        self.stats.dropped = self._worker.dropped
        return True

    def _analyze(self, job: dict) -> AudioOutcome:
        """worker 线程：只在这里等上游，且不设超时（慢就慢，别掐线程）。"""
        chunk = _normalize_gain(job["chunk"])
        return self.backend.analyze(chunk.tobytes(), SR)

    def _on_result(self, job: dict, outcome: AudioOutcome | None, error: BaseException | None,
                   elapsed: float) -> None:
        """回到事件循环线程：统计、日志、采纳结论。"""
        rid = int(job["rid"])
        ev = job.get("evidence")
        chunk = job["chunk"]
        if job.get("session_id") != self._session_id:
            self.stats.dropped_stale += 1
            print(f"[audio] 轮次 {rid} 丢弃 {elapsed:.2f}s：会话已切换，结论作废", flush=True)
            return
        if error is not None:
            self.stats.errors += 1
            outcome = AudioOutcome(backend=self.backend.name,
                                   seconds=chunk.size / float(SR),
                                   note=f"音频复核异常 {type(error).__name__}: {error}")
        elif outcome is None:  # pragma: no cover
            return
        # `slow` 只统计"超过预算但仍拿到分数"的轮次；超时且无分数的那种
        # 记在 invalid 上（与 recheck.py 同一口径，否则日志会自相矛盾）。
        if elapsed > self.timeout_s:
            if outcome.p_fake is not None:
                self.stats.slow += 1
                print(f"[audio] 轮次 {rid} 慢轮 {elapsed:.2f}s（预算 {self.timeout_s:.1f}s，仍采纳）",
                      flush=True)
            else:
                print(f"[audio] 轮次 {rid} 超时未取到结论 {elapsed:.2f}s"
                      f"（预算 {self.timeout_s:.1f}s）", flush=True)

        # 只有"拿到有效概率"才算一次成功的复核。HTTP 往返成功但返回 403/5xx/code!=0
        # 时 p_fake 是 None——那种情况记 invalid，不能记 ok，否则统计会骗人
        # （实测：上游 key 不对时 ok=3、p50 31.5ms，看着一切正常，其实一条结论都没有）。
        if outcome.p_fake is None:
            self.stats.invalid += 1
        else:
            self.stats.ok += 1
            # 直判轮的单次 HTTP 延迟并进 `direct_p50_ms`（下面记体感那段），
            # 不要再混进周期轮的 p50 —— 两条路径的延迟差的就是"等不等 12 秒周期"。
            if not job.get("direct"):
                self.stats.push(outcome.latency_ms)
        outcome.round_id = rid
        # A 路径的体感延迟单记一份：从"提交这句"到"拿到结论"，含 worker 排队，
        # 这才是用户能感知的那一段（周期轮的 p50_ms 只包 HTTP 调用）。
        if job.get("direct") and outcome.p_fake is not None:
            self.stats.push_direct(elapsed * 1000.0)

        self.stats.runs += 1
        payload = outcome.to_dict()
        payload["at"] = time.time()
        payload["valid"] = outcome.p_fake is not None
        payload["evidence"] = ev
        # 5号 要的「这一条是直判还是周期」：页面靠它加角标，不靠"延迟 < 1.5s"猜。
        payload["direct"] = bool(job.get("direct"))
        self._latest = payload
        # 一行日志：p 是模型分，ev 是物理痕迹，两者常常不一致——这正是不该只看 p 的原因。
        if ev:
            f = ev.get("features") or {}
            why = "；".join(ev.get("reasons") or []) or "-"
            print(
                f"[audio] 轮次 {rid} p={payload.get('p_fake')} "
                f"flat={f.get('flatness')} phase={f.get('phase_coh')} "
                f"hf={f.get('hf_ratio')} → {ev.get('state')}（{why}）",
                flush=True,
            )

    def set_session(self, session_id: str) -> None:
        self._session_id = str(session_id or "")

    def stop(self) -> None:
        self._worker.stop()
        self._started = False

    # ------------------------------------------------------------ 输出
    def latest(self) -> dict | None:
        if self._latest is None:
            return None
        out = dict(self._latest)
        out["age_s"] = round(max(0.0, time.time() - float(out.get("at", 0.0))), 2)
        return out

    def p_now(self) -> float | None:
        """当前可用的音频分：太旧、输入已断流、或此刻其实没声音，都返回 None。

        第三条是 2026-11-30 补的：客户端静音门控每秒还会发一包"心跳"静音，所以
        `_stale_input()` 判不出来（输入确实在更新，只是内容是零）；此时缓冲区尾部
        全是静音，可上一次说话段的分还挂在 stale_s 里，界面上就是"−240 dBFS 却
        p=0.95"，还会被融合当成"音频说它是 AI"。用尾部 1.5s 的电平兜住这一档。
        """
        if self._stale_input():
            return None
        tail = self._buf[-int(SR * 1.5):] if self._buf.size else self._buf
        if tail.size == 0:
            return None
        rms = float(np.sqrt(np.mean(np.square(tail.astype(np.float32) / 32768.0))) + 1e-12)
        if 20.0 * float(np.log10(rms)) < self.silence_floor_dbfs:
            return None
        latest = self.latest()
        if not latest:
            return None
        p = latest.get("p_fake")
        if p is None or float(latest.get("age_s", 1e9)) > self.stale_s:
            return None
        return float(p)

    def info(self) -> dict:
        return {
            "backend": self.backend.name if self.backend else "off",
            "available": bool(self.backend and self.backend.available),
            "reason": self.backend.reason if self.backend else "未配置",
            "window_s": self.window_s,
            "interval_s": self.interval_s,
            "min_new_s": self.min_new_s,
            "timeout_s": self.timeout_s,
            "min_voiced": self.min_voiced,
            "stale_s": self.stale_s,
            # A 路径开关：页面上要能分清"这条结论是直判还是周期"
            "direct": bool(self.direct),
            "direct_short_s": self.direct_short_s,
        }
