"""麦克风采集的实时可视化探针（P1 验收用）。

和 tools/probe_mic_asr.py 的区别：那个只往控制台打行；这个开一个置顶小窗，
把「正在采集 / 电平 / 有声 / 识别中 / 最近一句」直接画出来 —— 目的是让说话的人
知道"系统此刻确实在听"，也便于演示时录像。

用法：
    python tools/mic_cue.py                 # 一直跑到关窗
    python tools/mic_cue.py --seconds 40    # 40 秒后自动关
    python tools/mic_cue.py --device "麦克风阵列"

实现要点：
- 采集 + VAD 在子线程，Qt 只负责画；跨线程用 Signal（Qt 对象不能跨线程直接碰）。
- 电平条按 RMS 映射到 -60..-10 dBFS，避免峰值抖动（本机噪声峰值就有 -27）。
- 识别中把状态改成「识别中…」，识别完回「在听」并显示文本。
"""

from __future__ import annotations

GATE_MESSAGE = {
    "not_in_meeting": "当前不在会议里，未开始监听",
    "unknown_allowed": "未识别到会议，按放行处理（一直在听）",
    "off": "门控已关闭：一直在听",
    "in_meeting": "在会议里，正在监听",
}

import argparse
import atexit
import os
import queue
import sys
import threading
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from single_instance import claim, release  # noqa: E402  (tools/ 同目录)
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (QApplication, QLabel, QMenu, QSystemTrayIcon,
                               QVBoxLayout, QWidget)

from server.core.asr_sensevoice import AsrNotReady, SenseVoiceAsr
from server.core.audio_source import SourceSwitcher
from server.core.mic_vad import MicConfig, MicVad, dbfs, list_input_devices


class LevelBar(QWidget):
    """横向电平条：底下灰槽，上面绿/黄/红。"""

    def __init__(self) -> None:
        super().__init__()
        self._ratio = 0.0
        self.setMinimumHeight(14)

    def set_ratio(self, r: float) -> None:
        self._ratio = max(0.0, min(1.0, r))
        self.update()

    def paintEvent(self, _ev) -> None:  # noqa: N802 (Qt 命名)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#1b1f24"))
        p.drawRoundedRect(0, 0, w, h, 4, 4)
        if self._ratio > 0:
            color = QColor("#38d39f")
            if self._ratio > 0.85:
                color = QColor("#e0575b")
            elif self._ratio > 0.65:
                color = QColor("#e6c34a")
            p.setBrush(color)
            p.drawRoundedRect(0, 0, int(w * self._ratio), h, 4, 4)


class Bridge(QObject):
    """子线程 → 主线程的数据通道。"""

    level = Signal(float)
    state = Signal(str, str)      # (状态文本, 颜色)
    text = Signal(str)


class MicCue(QWidget):
    def __init__(self, device: str | None, threshold: float, min_silence: float,
                 recheck: bool = False, llm: bool = False,
                 publish: str | None = "http://127.0.0.1:8000",
                 always_recheck: bool = False,
                 source: str = "auto", meeting_only: bool = True) -> None:
        super().__init__()
        self.setWindowTitle("麦克风采集 · 实时")
        self.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        self.resize(560, 190)
        self._publish = publish
        self._pub = None
        # 产品定义：先看危险词，命中才打开鉴真模型（省算力，也不白送音频）
        self._always_recheck = bool(always_recheck)
        self._paused = threading.Event()
        self._tray: QSystemTrayIcon | None = None

        self.bridge = Bridge()
        self.bridge.level.connect(self._on_level)
        self.bridge.state.connect(self._on_state)
        self.bridge.text.connect(self._on_text)

        self.title = QLabel("● 正在采集麦克风")
        self.title.setFont(QFont("Microsoft YaHei", 15, QFont.Bold))
        self.title.setStyleSheet("color:#38d39f")

        self.sub = QLabel("")
        self.sub.setStyleSheet("color:#9aa4b2; font-size:12px")

        self.bar = LevelBar()

        self.readout = QLabel("在听…（请说话）")
        self.readout.setWordWrap(True)
        self.readout.setFont(QFont("Microsoft YaHei", 12))
        self.readout.setStyleSheet("color:#e6edf3")

        self.verdict = QLabel("语音鉴真：未接入（加 --recheck 试试）")
        self.verdict.setWordWrap(True)
        self.verdict.setFont(QFont("Microsoft YaHei", 12))
        self.verdict.setStyleSheet("color:#8b96a5")

        self.hint = QLabel("说完一句会显示识别文本；绿色=检测到语音，橙色=识别中")
        self.hint.setStyleSheet("color:#6b7583; font-size:11px")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 14, 18, 12)
        lay.setSpacing(8)
        lay.addWidget(self.title)
        lay.addWidget(self.sub)
        lay.addWidget(self.bar)
        lay.addWidget(self.readout)
        lay.addWidget(self.verdict)
        lay.addWidget(self.hint)
        self.setStyleSheet("background:#11151a; border-radius:10px")

        self._device = device
        self._threshold = threshold
        self._min_silence = min_silence
        self._source = source
        self._meeting_only = bool(meeting_only)
        self._src_label = "回环" if source in ("auto", "loopback") else "麦克风"
        # 2026-12-09 三条（2号 指派）：P0-a 会议门控 / P0-b 定时试听回环 / P0-c 显式源不混用。
        # 规则本身在 server/core/audio_source.py（可单测），这里只负责喂电平和换设备。
        self._audio_source = "loopback" if source in ("auto", "loopback") else "mic"
        self._audio_device = ""       # 实际设备名，stream() 打开设备后填
        self._want_source = None      # 想换到哪条源（非 None 时让 stream() 退出重开设备）
        self._switch_reason = ""
        self._last_mw_poll = 0.0      # 会议检测的轮询节流（0.5s 一次）
        self._mw_active = None        # 上一状态，只在变化时打日志
        self._pub = None
        self._recheck = recheck
        self._llm = llm
        self._listener = None
        self._watcher = None          # MeetingWatcher；_on_event 里读它拼 meeting 字段
        self._stop = threading.Event()
        # 设置页（/api/pet/settings）的消费者：2号 13:25 指出 listen_enabled /
        # min_speech_dbfs / level_filter 三项"只有球径有人读"，其余落在我这边。
        # 走文件轮询而不是 HTTP：同一个进程两个线程读自己磁盘上的 300 字节，比打接口便宜，
        # 也不会因为 8000 没起来就丢掉"用户点了停止监听"这种指令。
        self._settings_stop = threading.Event()   # listen_enabled=false → 真关设备
        self._level_filter = "all"                # all | warn_danger | danger_only
        self._settings_seen: dict | None = None
        self._gate_off = False   # 设置页关掉「会议门控」后 = 一直听
        self._restart_stream = threading.Event()  # VAD 概率改了 → 让 stream() 退出重开
        threading.Thread(target=self._watch_settings, daemon=True).start()
        # 周期心跳：安静开会时也要有 meeting/gate 可读（见 _beat_once）
        threading.Thread(target=self._beat_loop, daemon=True).start()
        self._q: queue.Queue = queue.Queue()
        self._worker = threading.Thread(target=self._run, daemon=True)
        self._worker.start()

        self._tick = QTimer(self)
        self._tick.timeout.connect(self._drain)
        self._tick.start(60)

        # 每 300ms 问一次复核器有没有新结论（结果由 on_event 回调统一入队）
        self._poll = QTimer(self)
        self._poll.timeout.connect(self._poll_recheck)
        self._poll.start(300)

        self._setup_tray()

    def _poll_recheck(self) -> None:
        if self._listener is not None:
            try:
                self._listener.poll()
            except Exception:  # noqa: BLE001 探针不该因为复核器抖动而崩
                pass

    # ---------- 采集线程 ----------
    # ---------- 设置页消费者（listen_enabled / VAD 概率 / 播报级别）----------
    def _pause_now(self) -> bool:
        """有效暂停 = 托盘点了暂停 **或** 设置页关了监听。"""
        return self._paused.is_set() or self._settings_stop.is_set()

    def _watch_settings(self) -> None:
        while not self._stop.is_set():
            try:
                self._apply_settings()
            except Exception:  # noqa: BLE001 - 读设置失败不该影响采集
                pass
            self._stop.wait(2.0)

    def _apply_settings(self) -> None:
        from server.core import pet_settings

        obj = pet_settings.load()
        if obj == self._settings_seen:
            return
        prev = self._settings_seen or {}
        self._settings_seen = obj
        self._level_filter = obj["level_filter"]

        gate_off = not bool(obj.get("gate_enabled", True))
        if gate_off != self._gate_off:
            self._gate_off = gate_off
            print("[mic] 设置页：会议门控%s"
                  % ("已关闭（一直听）" if gate_off else "已恢复"), flush=True)
            try:
                self._beat_once(force=True)
            except Exception:  # noqa: BLE001
                pass

        if not obj["listen_enabled"]:
            if not self._settings_stop.is_set():
                self._settings_stop.set()
                print("[mic] 设置页：已停止监听（真释放录音设备）", flush=True)
                self._q.put(("state", ("已停止监听", "#8b96a5")))
                self._q.put(("sub", "设置页关了监听 → 麦克风已关"))
        elif self._settings_stop.is_set():
            self._settings_stop.clear()
            print("[mic] 设置页：已恢复监听", flush=True)
            self._q.put(("sub", "设置页恢复监听"))

        # min_speech_dbfs 这个键名是历史债，值是 **VAD 概率**（2号 13:25 已确认）
        thr = float(obj["min_speech_dbfs"])
        if abs(thr - float(self._threshold)) >= 0.01:
            self._threshold = thr
            self._restart_stream.set()      # 阈值在 MicConfig 构造期读入，必须重开设备
            if prev:
                print(f"[mic] 设置页：VAD 门限 → {thr:.2f}（重开设备生效）", flush=True)

        if prev.get("level_filter") and prev["level_filter"] != obj["level_filter"]:
            print(f"[mic] 设置页：播报级别 → {obj['level_filter']}", flush=True)

    def _run(self) -> None:
        try:
            asr = SenseVoiceAsr()
            ms = asr.warmup()
            self._q.put(("sub", f"识别模型已就绪（加载 {ms}ms）"))
        except AsrNotReady as exc:
            self._q.put(("sub", f"! 识别模型未就绪：{exc}"))
            asr = None

        # P2：可选接上语音鉴真链路（说完一句 → 喂复核器 → 出结论）
        if self._recheck:
            try:
                from server.core.pet_listener import PetListener
                from server.api.main import make_audio_rechecker

                rk = make_audio_rechecker()
                if rk is None:
                    self._q.put(("verdict", ("语音鉴真：复核器不可用（看服务端日志）", "#e6c34a")))
                else:
                    llm = None
                    if self._llm:
                        from server.core.scam_llm import ScamLlmAsync

                        llm = ScamLlmAsync()
                        if not llm.available:
                            self._q.put(("verdict", (f"LLM 兜底：不可用（{llm.judge.disabled_reason}）", "#e6c34a")))
                            llm = None
                        else:
                            self._q.put(("verdict", ("LLM 兜底：已接入", "#8b96a5")))
                    # 逐句复核的等待时间必须比音频复核周期宽：AudioRechecker 默认 6 秒一轮，
                    # 但静音/不满窗口时会整轮跳过，句子里等 8 秒就判超时，连攒 3 次就弹
                    # 「复核超时，先按真人处理」——演示现场看到的红字就是这么来的。
                    # A 路径（单句直判）：开关由 `make_audio_rechecker()` 读
                    # `SHENYING_PET_AUDIO_DIRECT` / configs 决定，这里跟着复核器走，
                    # 不另设一套判断——两处各读一次环境变量迟早会读出两个值。
                    self._listener = PetListener(rk, llm=llm, prefilter=not self._always_recheck,
                                                 thinking_timeout_s=20.0,
                                                 error_after_failures=5,
                                                 direct=bool(getattr(rk, "direct", False)),
                                                 on_event=lambda ev: self._q.put(("event", ev)))
                    self._q.put(("verdict", ("语音鉴真：已接入", "#8b96a5")))
                    # 推给服务端，前端（5号的玻璃球）只订阅 8000 /ws/pet 就能读到。
                    # 单独一层：HTTP 在主线程上跑会把电平条卡住（见 pet_publish 注释）。
                    if self._publish:
                        try:
                            from server.core.pet_publish import PetPublisher

                            self._pub = PetPublisher(self._publish).start()
                            self._q.put(("verdict", (f"事件推送：→ {self._publish}", "#8b96a5")))
                        except Exception as exc:  # noqa: BLE001
                            self._q.put(("verdict", (f"事件推送不可用：{exc}", "#e6c34a")))
                    else:
                        self._pub = None
            except Exception as exc:  # noqa: BLE001 接不上也不该让探针起不来
                self._q.put(("verdict", (f"语音鉴真：接入失败 {exc}", "#e0575b")))

        cfg = MicConfig(device=self._device, threshold=self._threshold,
                        min_silence_s=self._min_silence, source=self._source)
        vad = MicVad(cfg)

        # 12-11：`--source loopback` 但机器上没有回环（只有耳机、或回环被会议软件独占）时
        # `mic_vad.resolve_source()` 会打 WARN 后退回 auto。这里先探一次，把界面上的
        # 音频源标签与推给服务端的 `audio_source` 一起改过来——否则页面上写着"回环"、
        # 实际在听麦克风，复盘时会当成"回环没收到声音"。
        if self._source == "loopback":
            try:
                from server.core.mic_vad import _pick_loopback  # noqa: PLC0415

                _ = _pick_loopback(cfg.device).name
            except Exception as exc:  # noqa: BLE001
                self._audio_source = "auto"
                self._src_label = "麦克风(回环不可用)"
                self._q.put(("verdict", (f"⚠ 回环不可用（{exc}），已退回自动选源", "#e6c34a")))

        # 会议门控：不在会议里就不跑识别（也不喂鉴真），避免平时一直转写。
        watcher = None
        if self._meeting_only:
            try:
                from server.core.meeting_watch import MeetingWatcher

                watcher = MeetingWatcher()
                self._watcher = watcher       # G3：让事件带上"现在在不在会议里"
                self._q.put(("sub", f"会议门控：开（当前 {watcher.current().app or '无会议'}）"))
            except Exception as exc:  # noqa: BLE001
                self._q.put(("sub", f"会议门控不可用（{exc}），按一直识别处理"))
                watcher = None

        def in_meeting() -> bool:
            """ASR 门控：不在会议里就不转写、不喂鉴真。

            `source="unknown"`（进程没认出、只是回环里有人声）默认**不算会议**——
            否则任何声音都会把门控全打开，等于常开麦克风。要恢复旧行为设
            `SHENYING_GATE_UNKNOWN_MEETING=1`。详见 `meeting_watch.counts_as_meeting`。
            """
            if self._gate_off:
                return True
            if watcher is None:
                return True
            try:
                from server.core.meeting_watch import counts_as_meeting

                allow_unknown = os.getenv("SHENYING_GATE_UNKNOWN_MEETING", "") == "1"
                return counts_as_meeting(watcher.current(), allow_unknown=allow_unknown)
            except Exception:  # noqa: BLE001
                return True

        def meeting_active() -> bool:
            """换源用的会议判定，与 ASR 门控**故意不同**：

            - 门控关掉（watcher is None，`--no-meeting-gate`）→ 按"会议外"处理，
              否则 P0-a 会让演示现场永远切不到麦克风；
            - 检测异常 → 按"会议里"处理，宁可先不切，也别把会议音频弄丢。
            """
            if self._gate_off:
                return False
            if watcher is None:
                return False
            try:
                return bool(watcher.current().active)
            except Exception:  # noqa: BLE001
                return True

        # 回环静音 6 秒 → 切麦克风（演示时对方没开麦也能听到现场说话）
        # 三条规则（P0-a/b/c）在 server/core/audio_source.py 里，可单独测。
        self._voiced_at = time.monotonic()
        self._switcher = SourceSwitcher(self._source, now=self._voiced_at)

        def on_block(_n: int, _t: float, lvl: float) -> None:
            self._q.put(("level", lvl))

            # 门控态心跳：状态一变立刻推一条（"在不在听"必须有话说）。
            # 12-10 二次修：原来只有门控**拦住**时才走到这里，在会议里安静听的时候
            # 一个事件都不发，页面就一直显示"会议状态未上报"。现在周期心跳在
            # `_beat_loop` 里无条件跑，这里只负责"变化立刻推"。
            # 12-13 修：原来这里是 force=True，而 on_block 每 20ms 被调一次 ——
            # 等于每秒往 /api/pet/event 灌 50 条 idle，200 条的历史缓存 4 秒被刷空
            # （导出里"触发警告的那句话"永远找不到，dropped 一路涨）。
            # force=False 时"变了立刻推"照样成立，没变就按 10 秒节流。
            self._beat_once()
            # device_name 只有 stream() 打开设备后才有；留着给事件里的 audio_device 用
            got = getattr(vad, "device_name", "")
            if got:
                self._audio_device = got
            # 会议状态必须"喂 + 轮询"两条都做：current() 只回上一次 poll() 的缓存，
            # 以前这里只读不 poll，导致门控永远看到"不在会议"（P0-a 等于没生效）。
            if watcher is not None:
                nowm = time.monotonic()
                try:
                    watcher.note_audio(lvl, nowm)
                    if nowm - self._last_mw_poll >= 0.5:
                        self._last_mw_poll = nowm
                        watcher.poll(nowm)
                except Exception:  # noqa: BLE001 检测抖动不该打断采集
                    pass
            active_now = meeting_active()
            if active_now != self._mw_active:
                self._mw_active = active_now
                label = "在会议里" if active_now else "不在会议里"
                extra = ""
                if active_now and watcher is not None:
                    cur = watcher.current()
                    extra = (f"（{getattr(cur, 'app', '') or '未知'} · "
                             f"{getattr(cur, 'reason', '')}）")
                print(f"[mic] 会议状态 → {label}{extra}", flush=True)
                self._q.put(("sub", f"会议状态：{label}"))
            target, reason = self._switcher.feed(
                lvl > cfg.silence_dbfs, time.monotonic(), active_now
            )
            if target and self._want_source is None:
                self._switch_reason = reason
                self._want_source = target

        def on_utt(u) -> None:
            self._q.put(("state", ("识别中…", "#e6c34a")))
            if not in_meeting():
                self._q.put(("text", f"（不在会议里，未识别）{u.speech_s:.2f}s / {u.rms_dbfs:.1f}dBFS"))
                self._q.put(("state", ("不在会议", "#8b96a5")))
                return
            t0 = time.monotonic()
            if asr is not None:
                try:
                    txt, _ms = asr.transcribe(u.pcm)
                except Exception as exc:  # noqa: BLE001 识别失败不该打断采集
                    txt = f"（识别失败：{exc}）"
            else:
                txt = "（没有识别模型）"
            cost = (time.monotonic() - t0) * 1000
            self._q.put(("text", f"«{txt}»   {u.speech_s:.2f}s / {u.rms_dbfs:.1f}dBFS / 识别 {cost:.0f}ms"))
            self._q.put(("state", ("在听…", "#38d39f")))
            if self._listener is not None:
                self._listener.note_utterance(u, text=txt)

        try:
            # 暂停要真的"关设备"，不是静音（授权文案里承诺的就是这个）。
            # 做法：暂停时让 stream() 的 stop() 返回 True → with mic.recorder 退出 →
            # 设备释放；恢复时重新进一次 stream()，设备重新打开。
            while not self._stop.is_set():
                if self._pause_now():
                    time.sleep(0.1)
                    continue
                # 设置页改了 VAD 概率：阈值只在 MicConfig 构造期读入，只能重建对象重开设备
                if self._restart_stream.is_set() or getattr(self, "_vad_thr", None) != self._threshold:
                    self._restart_stream.clear()
                    self._vad_thr = self._threshold
                    cfg = MicConfig(device=self._device, threshold=self._threshold,
                                    min_silence_s=self._min_silence, source=self._source)
                    vad = MicVad(cfg)
                try:
                    vad.stream(
                        on_utterance=on_utt,
                        stop=lambda: (self._stop.is_set() or self._pause_now()
                                      or self._want_source is not None
                                      or self._restart_stream.is_set()),
                        on_block=on_block,
                    )
                except Exception as exc:  # noqa: BLE001 设备被占用等
                    self._q.put(("state", (f"采集失败：{exc}", "#e0575b")))
                    # 出错别忙转：否则一条坏设备会把 CPU 打满
                    for _ in range(20):
                        if self._stop.is_set() or self._pause_now():
                            break
                        time.sleep(0.1)
                # 换源：让 stream() 退出（释放设备）后在这里重开，device 才真的换掉
                if self._want_source and not self._stop.is_set():
                    self._apply_source(cfg, self._want_source, self._switch_reason)
        except Exception as exc:  # noqa: BLE001
            self._q.put(("state", (f"采集失败：{exc}", "#e0575b")))

    # ---------- 换源 ----------
    def _apply_source(self, cfg, target: str, reason: str) -> None:
        """换音频源：改 cfg + 记事件 + 排下一次试听。

        `stream()` 每次都调 `resolve_source(self.cfg)`，所以只改 cfg 就能换设备；
        必须让上一次 stream() 先退出（with mic.recorder 退出才释放设备）。
        """
        self._want_source = None
        now = time.monotonic()
        cfg.source = target
        self._audio_source = target
        self._src_label = "回环" if target == "loopback" else "麦克风"
        self._switcher.apply(target, now)
        if target == "mic":
            self._q.put(("state", ("在听…（麦克风）", "#38d39f")))
        else:
            self._q.put(("state", ("在听…（回环）", "#38d39f")))
        print(f"[mic] 换源 → {self._src_label}（{reason}）", flush=True)
        self._push_source(target, reason)

    def _push_source(self, target: str, reason: str) -> None:
        """把换源记进事件流。

        2026-12-09 14:27 改：`--quiet`（桌宠常驻/演练）下**不再推换源事件**，只打日志。
        起因是演练前自检抓到：回环静音 6 秒会触发"切麦克风"，恢复又切回来，这条
        `listening/info` 事件会把 2 秒前的 `alert/danger` 顶掉——红球变绿、气泡被换掉，
        看起来像"告警消失了"。换源本身照做（`_apply_source` 里照常改 cfg 与打印），
        只是不上事件流；交互模式（非 --quiet）仍照旧推，方便调试时看现在在哪条源上。
        """
        if target == "mic":
            msg = "对方没声音，先听这台电脑的麦克风"
            frm, to = "回环", "麦克风"
        else:
            msg = "回环又听到声音了，改回会议音频"
            frm, to = "麦克风", "回环"
        d = {
            "status": "listening",
            "message": msg,
            "message_level": "info",
            "evidence": {"source_switch": {"from": frm, "to": to, "reason": reason}},
            "ts": time.time(),
        }
        self._enrich(d)          # meeting/silent/audio_source/audio_device 一起补上
        self._q.put(("verdict", (f"{msg}（{reason}）", "#8b96a5")))
        if getattr(self, "_quiet", False):
            print(f"[mic] 换源不推事件（--quiet，避免顶掉告警）：{msg}（{reason}）", flush=True)
            return
        pub = getattr(self, "_pub", None)
        if pub is not None:
            try:
                pub.publish(d)
            except Exception:  # noqa: BLE001 推不出去也不该影响采集
                pass

    # ---------- UI 槽 ----------
    def _on_level(self, d: float) -> None:
        self._ratio = max(0.0, min(1.0, (d + 60.0) / 50.0))
        self.bar.set_ratio(self._ratio)
        talking = d > -40.0
        self.sub.setText(f"{self._dev_name}   电平 {d:.1f}dBFS{'  · 有声音' if talking else ''}")

    def _on_state(self, text: str, color: str) -> None:
        self.title.setText(f"● {text}")
        self.title.setStyleSheet(f"color:{color}")

    def _on_text(self, text: str) -> None:
        self.readout.setText(text)

    def _meeting_dict(self) -> dict:
        """当前会议状态（G3：前端要能显示"腾讯会议 · 已监听"）。

        `PetHub.update()` 是整份 dict 透传，多这个顶层字段不会被掐；
        但字段形状由 2号 2026-12-09 定死，别改键名：
            {"active": bool, "app": wemeeting|qq|wechat|unknown, "title": str,
             "since_s": float, "source": process|title|unknown}
        """
        w = self._watcher
        if w is None:
            return {"active": False, "app": "", "title": "", "since_s": 0.0, "source": "off"}
        try:
            cur = w.current()
        except Exception:  # noqa: BLE001 - 检测失败不该让事件发不出去
            return {"active": False, "app": "", "title": "", "since_s": 0.0, "source": "error"}
        return {
            "active": bool(getattr(cur, "active", False)),
            "app": str(getattr(cur, "app", "") or ""),
            "title": str(getattr(cur, "title", "") or ""),
            "since_s": round(float(getattr(cur, "since_s", 0.0) or 0.0), 1),
            "source": str(getattr(cur, "source", "") or ""),
        }


    # ---- 门控心跳（12-10 21:3x）------------------------------------
    # 为什么要周期发：/api/pet/state 是"最后一帧事件"的快照，没事件就是旧数据。
    # 页面靠 meeting / gate 判断"桌宠到底连上没有、在不在听"，只靠告警和换源事件
    # 撑不起来——安静开会时一整天都不会有一条。
    def _beat_once(self, force: bool = False) -> None:
        gate_now = self._gate_value()
        now = time.monotonic()
        changed = gate_now != getattr(self, "_gate_last", None)
        if not force and not changed and now - getattr(self, "_gate_pub_at", 0.0) < 10.0:
            return
        # 告警刚发过就别抢镜：球的红/黄有 keep 窗口，被一条 info 心跳顶掉会像"没报"
        if now - getattr(self, "_last_alert_at", 0.0) < 8.0:
            return
        self._gate_last = gate_now
        self._gate_pub_at = now
        d = {"status": "idle" if gate_now != "in_meeting" else "listening",
             "message": GATE_MESSAGE.get(gate_now, ""),
             "message_level": "info", "gate": gate_now,
             "evidence": {"gate": {"value": gate_now}}, "ts": time.time()}
        try:
            self._enrich(d)
        except Exception:  # noqa: BLE001
            pass
        pub = getattr(self, "_pub", None)
        # 心跳**不看 --quiet**：quiet 只是"别让换源事件顶掉告警"，
        # 而门控态是唯一能把"在不在听"告诉页面的通道。
        if pub is not None:
            try:
                pub.publish(d)
            except Exception:  # noqa: BLE001 推不出去不影响采集
                pass

    def _beat_loop(self) -> None:
        while True:
            time.sleep(5.0)
            try:
                self._beat_once()
            except Exception as exc:  # noqa: BLE001
                print(f"[dbg] 心跳循环异常 {exc!r}", flush=True)

    def _gate_value(self) -> str:
        """门控四态（给页面看"到底有没有在听"）。

        - off：`--no-meeting-gate`，一直在听；
        - in_meeting：在会议里，正常听；
        - not_in_meeting：门控拦住，**没在听**（这是页面必须显眼提示的那种）；
        - unknown_allowed：只认不出会议（进程没认出、回环里有人声），按放行处理。
        """
        if self._gate_off or not self._meeting_only:
            return "off"
        w = getattr(self, "_watcher", None)
        if w is None:
            return "off"
        try:
            from server.core.meeting_watch import counts_as_meeting

            cur = w.current()
            allow_unknown = os.getenv("SHENYING_GATE_UNKNOWN_MEETING", "") == "1"
            if counts_as_meeting(cur, allow_unknown=allow_unknown):
                return "in_meeting" if getattr(cur, "active", False) else "unknown_allowed"
            return "not_in_meeting"
        except Exception:  # noqa: BLE001 读不到就当放行，和 in_meeting() 一致
            return "unknown_allowed"

    def _enrich(self, d: dict) -> dict:
        """给事件补上"每次都该有"的四个字段：meeting / silent / audio_source / audio_device。

        为什么要抽成一个函数：`_push_source()` 原来自己拼了一个事件 dict，
        里面**没有 meeting 和 silent**——换源事件一进 hub，`/api/pet/state` 上那两个
        字段就整个消失了（实测 13:33：`message="对方没声音，先听这台电脑的麦克风"`，
        meeting=None）。2号 13:45 报"没有 meeting"有一部分就是这条造成的，
        不只是"旧进程"。以后任何新事件都从这里过一遍，别再各拼一份。
        """
        try:
            d["meeting"] = self._meeting_dict()
        except Exception:  # noqa: BLE001 - 检测失败不该让事件发不出去
            pass
        d["audio_source"] = self._audio_source
        d["audio_device"] = self._audio_device
        try:
            from server.core.pet_settings import is_silent

            d["silent"] = is_silent(str(d.get("message_level") or ""), self._level_filter)
        except Exception:  # noqa: BLE001
            d["silent"] = False
        d["gate"] = self._gate_value()
        # A 路径的两个标记提到顶层：hub 原样透传，`/api/pet/history` 的每条也就能带上。
        #   direct  —— 这条结论是单句直判还是周期聚合（5号 的角标靠它，不靠延迟猜）
        #   bubble  —— 这次要不要弹气泡；false = 认了这件事但别重复打扰（4号 的验收点：
        #              去重去的是气泡，球的状态和危险窗口都不回落）
        evd = d.get("evidence") or {}
        d["direct"] = bool(evd.get("direct", False))
        d["bubble"] = bool(evd.get("bubble", True))
        return d

    def _on_event(self, ev) -> None:
        """PetListener 的事件 → 一行结论（状态点也顺手变一下）。"""
        d = ev.to_dict() if hasattr(ev, "to_dict") else dict(ev)
        # G3：会议状态挂在事件顶层，不动六态枚举（六态是契约，会议是字段）
        self._enrich(d)
        p = d.get("evidence", {}).get("voice_p")
        head = {"alert": "⚠ ", "error": "? ", "thinking": "… "}.get(d.get("status", ""), "")
        tail = f"   p={p:.2f}" if isinstance(p, (int, float)) else ""
        color = {"danger": "#e0575b", "warn": "#e6c34a"}.get(d.get("message_level", ""), "#8b96a5")
        self.verdict.setText(f"语音鉴真：{head}{d.get('message', '')}{tail}")
        self.verdict.setStyleSheet(f"color:{color}")
        # 告警/警告留个时间戳，周期心跳据此避让（见 _beat_once）
        if str(d.get("status") or "") in ("alert", "danger") or \
                str(d.get("message_level") or "") in ("warn", "danger"):
            self._last_alert_at = time.monotonic()
        if self._pub is not None:
            # 非阻塞：HTTP 走后台线程，慢也只丢旧事件，不卡电平条
            self._pub.publish(d)

    def _drain(self) -> None:
        while True:
            try:
                kind, payload = self._q.get_nowait()
            except queue.Empty:
                return
            if kind == "level":
                self._on_level(payload)
            elif kind == "state":
                self._on_state(*payload)
            elif kind == "text":
                self._on_text(payload)
            elif kind == "sub":
                self.sub.setText(payload)
            elif kind == "event":
                self._on_event(payload)
            elif kind == "verdict":
                text, color = payload
                self.verdict.setText(text)
                self.verdict.setStyleSheet(f"color:{color}")

    @property
    def _dev_name(self) -> str:
        devs = list_input_devices()          # [(id, 名字)]
        if self._device:
            for did, name in devs:
                if self._device in (did, name):
                    return name
            return self._device
        return devs[0][1] if devs else "（未找到麦克风）"

    # ---------- 托盘（最小开关） ----------
    def _tray_icon(self, on: bool, size: int = 32) -> QIcon:
        """不引资源文件：现画一个圆点。绿=在听，灰=已暂停。"""
        pm = QPixmap(size, size)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setBrush(QColor("#38d39f" if on else "#6b7583"))
        p.setPen(Qt.NoPen)
        p.drawEllipse(3, 3, size - 6, size - 6)
        p.end()
        return QIcon(pm)

    def _setup_tray(self) -> None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            self._q.put(("sub", "托盘不可用（这台机器没有系统托盘），用窗口关掉即可停止采集"))
            return
        tray = QSystemTrayIcon(self._tray_icon(True), self)
        tray.setToolTip("声影鉴真 · 麦克风在听")
        menu = QMenu()
        self._act_toggle = QAction("暂停监听（关麦克风）", self)
        self._act_toggle.triggered.connect(self.toggle_pause)
        act_show = QAction("显示探针窗", self)
        act_show.triggered.connect(self._raise)
        act_quit = QAction("退出", self)
        act_quit.triggered.connect(self.close)
        menu.addAction(self._act_toggle)
        menu.addAction(act_show)
        menu.addSeparator()
        menu.addAction(act_quit)
        tray.setContextMenu(menu)
        tray.activated.connect(lambda reason: self._raise() if reason == QSystemTrayIcon.Trigger else None)
        tray.show()
        self._tray = tray

    def _raise(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def toggle_pause(self) -> bool:
        """暂停/恢复。返回 True 表示现在是"已暂停"。"""
        paused = not self._paused.is_set()
        if paused:
            self._paused.set()
            self._q.put(("state", ("已暂停（麦克风已关）", "#6b7583")))
            self._q.put(("text", "已暂停：录音设备已释放，程序没有在听"))
            self._q.put(("level", -120.0))
        else:
            self._paused.clear()
            self._q.put(("state", ("在听…", "#38d39f")))
            self._q.put(("text", "已恢复：重新打开麦克风"))
        if self._tray is not None:
            self._tray.setIcon(self._tray_icon(not paused))
            self._tray.setToolTip("声影鉴真 · " + ("麦克风已暂停" if paused else "麦克风在听"))
            self._act_toggle.setText("继续监听（开麦克风）" if paused else "暂停监听（关麦克风）")
        return paused

    def closeEvent(self, ev) -> None:  # noqa: N802
        self._stop.set()
        if self._tray is not None:
            self._tray.hide()
        super().closeEvent(ev)


def main() -> int:
    ap = argparse.ArgumentParser(description="麦克风采集实时可视化探针")
    ap.add_argument("--device", default=None)
    ap.add_argument("--threshold", type=float, default=0.35)
    ap.add_argument("--min-silence", type=float, default=0.8)
    ap.add_argument("--seconds", type=float, default=0.0, help="多少秒后自动关窗（0=不自动关）")
    ap.add_argument("--recheck", action="store_true", help="接上语音鉴真链路（P2）")
    ap.add_argument("--llm", action="store_true", help="再接 LLM 兜底（P3 第三层，需配 SHENYING_LLM_*）")
    ap.add_argument("--publish", default="http://127.0.0.1:8000",
                    help="把事件推给服务端供前端订阅")
    ap.add_argument("--no-publish", action="store_true", help="不推事件（调试用）")
    ap.add_argument("--always-recheck", action="store_true",
                    help="每句都送鉴真（默认只在命中危险词后开窗口）")
    ap.add_argument("--source", choices=["auto", "loopback", "mic"], default="auto",
                    help="采集源：auto=先回环后麦克风，loopback=系统回环，mic=物理麦克风")
    ap.add_argument("--no-meeting-gate", action="store_true",
                    help="不按会议门控（默认：不在会议里不跑识别）")
    ap.add_argument("--quiet", action="store_true",
                    help="隐藏探针窗、保留托盘（演示用：桌面别出现探针，监听照跑、状态照报）")
    ap.add_argument("--no-gui", action="store_true",
                    help="完全不建 GUI（无窗无托盘，纯后台）；与 --quiet 同给时以 --quiet 为准")
    ap.add_argument("--i-consent", action="store_true", help="跳过麦克风授权弹窗，直接记为已授权（自动化用）")
    ap.add_argument("--pause-after", type=float, default=0.0,
                    help="测试钩子：N 秒后自动暂停（验证「关设备」而不是静音）")
    ap.add_argument("--resume-after", type=float, default=0.0,
                    help="测试钩子：N 秒后自动恢复（需配合 --pause-after）")
    args = ap.parse_args()

    # 2026-12-09：单实例闸。launch_all 用 out\*.pid 记账，但手工起的实例以前不写 pid，
    # 于是它会再起一份 —— 实测两套 mic_cue 抢同一个回环，声音忽有忽无、很难归因。
    _ok, _other = claim("pet")
    if not _ok:
        print(f"[mic] 已经有一份在跑（pid={_other}），本进程退出", flush=True)
        return 3
    atexit.register(lambda: release("pet"))

    app = QApplication(sys.argv)

    # 麦克风常开是要**先问过**的：文案与版本号在 client/consent.py + client/ui.py。
    # 拒绝就整个退出（不是静音——用户不同意，程序就不该读设备）。
    from client import consent as _consent

    if args.i_consent and not _consent.is_mic_accepted():
        _consent.save_mic_accepted({"via": "cli"})
        print("[mic] 已按 --i-consent 记录麦克风授权", flush=True)
    if not _consent.is_mic_accepted():
        from client.ui import MicConsentDialog

        dlg = MicConsentDialog(None)
        if dlg.exec() != dlg.Accepted:
            print("[mic] 未授权，退出", flush=True)
            return 2

    w = MicCue(args.device, args.threshold, args.min_silence, recheck=args.recheck,
               llm=args.llm,
               publish=(None if args.no_publish else (args.publish or None)),
               always_recheck=args.always_recheck,
               # 2026-12-09：这两个以前忘了传，命令行给了也白给——
               # `--source loopback` 实际跑的是 auto，会议门控也永远"不在会议里"。
               source=args.source,
               meeting_only=not args.no_meeting_gate)
    # --quiet：建 GUI 但不显示主窗（托盘常驻）；--no-gui：连托盘都不要（纯后台）。
    # 两者同时给时以 --quiet 为准（托盘留着，出问题还能手动显示/退出）。
    quiet = bool(args.quiet or args.no_gui)
    w._quiet = quiet          # 换源事件要不要推给 /api/pet（见 _push_source）
    if quiet:
        # 隐藏主窗后不能一个可见窗口都没有：Qt 的默认行为是"最后一个窗口关闭即退出"，
        # 那样进程会静默死掉、用户以为在监听。托盘图标撑着事件循环，并显式关掉该行为。
        app.setQuitOnLastWindowClosed(False)
        if args.no_gui and not args.quiet and w._tray is not None:
            w._tray.hide()
            print("[mic] --no-gui：无窗口、无托盘，纯后台", flush=True)
        else:
            # 托盘是这套静默模式唯一可见的入口：连它都没有，就等于"看不见的常驻进程"，
            # 用户只能靠任务管理器关掉——所以把有没有托盘打出来，便于现场一眼确认。
            has_tray = w._tray is not None and w._tray.isVisible()
            print("[mic] --quiet：探针窗已隐藏，托盘%s（右键可显示/退出）"
                  % ("常驻" if has_tray else "不可用"), flush=True)
    else:
        w.show()
    if args.pause_after > 0:
        QTimer.singleShot(int(args.pause_after * 1000), w.toggle_pause)
    if args.resume_after > 0:
        QTimer.singleShot(int(args.resume_after * 1000), w.toggle_pause)
    if args.seconds > 0:
        # 静默模式下 setQuitOnLastWindowClosed(False) 会让 close() 只关窗不退进程，
        # 所以自动关窗必须连 app.quit() 一起做。
        def _bye() -> None:
            w.close()
            app.quit()

        QTimer.singleShot(int(args.seconds * 1000), _bye)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
