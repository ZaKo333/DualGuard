"""麦克风常开监听 + Silero VAD 切句（桌宠 P1 的第一段）。

和 `server/core/audio_recheck.py` 那一套（会议回环、能量判据）是**两条链路**：

| | 会议回环（现有产品） | 本机麦克风（桌宠） |
|---|---|---|
| 声源 | 系统播放里那一路（对方的声音） | 本机麦克风（用户和身边的人） |
| 静音 | 常常是数字静音（-240dBFS） | 总有底噪，能量判据会一直"有声音" |
| 切句 | 不需要，攒够 4.04s 就送 | **必须切**，用户一句一句说 |

所以这里用 Silero VAD（`sherpa-onnx` 自带，不需要新装依赖，也不碰 torch），
能量只用来做二次过滤和统计。

三个刻意的选择：

1. **采集用 `soundcard` 而不是 `sounddevice`**：本环境没装 sounddevice，而 soundcard
   已经在用（回环那套），少一个依赖少一个坑。注意两者的已知冲突：`comtypes` 不能和
   `soundcard` 同进程，这里不引入 comtypes。
2. **VAD 的 `min_silence_duration` 默认 0.5s、`min_speech_duration` 0.25s**：会议室里
   有人插话时句尾常被切断，0.5s 太短会把一句话劈成两半；默认给 0.8s 更稳，命令行可调。
3. **切出来的片段做电平归一化前先算 rms**：统计要用原始电平，归一化只影响送 ASR 的副本。

接口只暴露"有话说完了"这一件事，上层（桌宠状态机 / 鉴真触发）不关心 VAD 细节。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

import numpy as np

# 第五轮 N9：回环/麦克风偶发丢帧时 soundcard 每 20ms 刷一条
# `SoundcardRuntimeWarning: data discontinuity in recording`，把 launcher_pet.log
# 顶到 5.8MB/h，真正有用的 [audio]/[gate] 反而被埋掉。丢帧本身由 VAD 的重采样兜着，
# 这里只关掉警告，不关采集。
try:
    import warnings as _warnings

    import soundcard as _sc

    _warnings.filterwarnings("ignore", category=_sc.SoundcardRuntimeWarning)
except Exception:  # noqa: BLE001
    pass

SR = 16000
BLOCK_MS = 20                      # Silero VAD 要求 512 样本窗口 @16k，20ms=320 也行，内部会攒
PROJECT_ROOT = Path(__file__).resolve().parents[3]
VAD_MODEL_DEFAULT = PROJECT_ROOT / "模型资源" / "asr" / "vad" / "silero_vad.onnx"


@dataclass
class MicConfig:
    sample_rate: int = SR
    block_ms: int = BLOCK_MS
    device: str | int | None = None        # None = 系统默认麦克风
    # 采集源：loopback = 系统回环（会议里对方的声音走这条），mic = 物理麦克风，
    # auto = 先试回环、不可用再退回麦克风（在线切换由调用方负责，见 tools/mic_cue.py）
    source: str = "auto"
    threshold: float = 0.35                # Silero 语音概率门限（0.5 在本机麦克风上测不到，见文档）
    min_silence_s: float = 0.8             # 句尾静音多久算说完
    min_speech_s: float = 0.25             # 短于这个的 burst 丢掉（咳嗽/敲键盘）
    max_speech_s: float = 30.0             # 单句上限，防"一直说"把缓冲撑爆
    vad_model: Path = VAD_MODEL_DEFAULT
    silence_dbfs: float = -50.0            # RMS 低于这个电平直接跳过（麦克风环境噪声约 -55）


@dataclass
class Utterance:
    """一句完整的话（VAD 切出来的）。"""
    pcm: np.ndarray                        # int16 单声道
    t_start: float                         # 相对开录的秒数
    t_end: float
    rms_dbfs: float
    speech_s: float
    text: str = ""                         # 由上层填（ASR 结果）
    asr_ms: float = 0.0

    @property
    def duration_s(self) -> float:
        return self.pcm.size / SR


def dbfs(pcm: np.ndarray) -> float:
    """RMS 电平（dBFS）。

    麦克风场景**不能看峰值**：本机房环境噪声峰值就有 -27dBFS（键盘、风扇、远处说话），
    按峰值判"有声"会 95% 的块都算有声，门等于没有。RMS 才分得开环境噪声（约 -55）
    和正常说话（约 -30~-20）。
    """
    if pcm.size == 0:
        return -120.0
    x = pcm.astype(np.float32) / 32768.0
    rms = float(np.sqrt(np.mean(np.square(x))))
    return round(20.0 * np.log10(rms), 1) if rms > 1e-7 else -120.0


def block_dbfs(block_f32: np.ndarray) -> float:
    """把 soundcard 的 float32 块（±1.0）换算成 dBFS。

    为什么单独一个函数：`dbfs()` 的契约是 **int16 输入**（除 32768）。2026-12-09 之前
    `stream()` 直接把 float32 喂进去，每块系统性低约 90 dB（真实 -6.7 报成 -96.7），
    于是"静音 6 秒切麦克风"和"试听回环"永远判没声。抽成函数是为了能被无设备的单测钉住。
    """
    pcm16 = np.clip(np.asarray(block_f32, dtype=np.float32).reshape(-1) * 32767.0,
                    -32768, 32767).astype(np.int16)
    return dbfs(pcm16)


def peak_dbfs(pcm: np.ndarray) -> float:
    if pcm.size == 0:
        return -120.0
    peak = float(np.max(np.abs(pcm.astype(np.float32)))) / 32768.0
    return round(20.0 * np.log10(peak), 1) if peak > 1e-6 else -120.0


def list_input_devices() -> list[tuple[str, str]]:
    """返回 [(id, 名字)]。id 可以直接传给 `MicConfig.device`。"""
    import soundcard as sc

    out: list[tuple[str, str]] = []
    for mic in sc.all_microphones(include_loopback=False):
        out.append((str(mic.id), mic.name))
    return out


def _is_virtual(name: str) -> bool:
    """虚拟声卡判定。本机默认麦克风就是个虚拟设备（Steam Streaming Microphone），
    采出来是数字静音 -180dBFS —— 不排除掉的话，桌宠会"永远听不见"。"""
    low = name.lower()
    return any(k in low for k in ("steam streaming", "virtual", "vb-audio", "voicemeeter", "cable input"))


def _pick_mic(device: str | int | None):
    import soundcard as sc

    if device is None:
        mics = sc.all_microphones(include_loopback=False)
        if not mics:
            raise RuntimeError("系统里没有可用的录音设备")
        # 优先真实设备；全都虚拟才退回默认
        for mic in mics:
            if not _is_virtual(mic.name):
                return mic
        return sc.default_microphone()
    if isinstance(device, int):
        mics = sc.all_microphones(include_loopback=False)
        if not 0 <= device < len(mics):
            raise ValueError(f"麦克风序号越界：{device}（共 {len(mics)} 个）")
        return mics[device]
    return sc.get_microphone(id=str(device), include_loopback=False)


def _pick_loopback(device: str | int | None = None):
    """系统回环设备（录"对方在会议里说的话"必须走这条）。

    soundcard 把回环设备当成 microphone 暴露，但只在 include_loopback=True 时才列出来。
    device 给的是**扬声器**的名字/序号，也可以是回环设备自己的名字。
    """
    import soundcard as sc

    if isinstance(device, str) and device:
        try:
            return sc.get_microphone(id=str(device), include_loopback=True)
        except Exception:  # noqa: BLE001 名字不是回环设备时退回默认扬声器
            pass
    speakers = sc.all_speakers()
    if isinstance(device, int) and 0 <= device < len(speakers):
        spk = speakers[device]
    else:
        spk = sc.default_speaker()
    return sc.get_microphone(id=str(spk.name), include_loopback=True)


def resolve_source(cfg: "MicConfig"):
    """按 cfg.source 选采集设备，返回 (设备, 标签)。标签用于日志与界面显示。"""
    src = (cfg.source or "auto").lower()
    if src == "mic":
        mic = _pick_mic(cfg.device)
        return mic, "麦克风"
    if src == "loopback":
        # 12-11：显式 loopback 打不开时不要直接抛——桌宠默认源已经是 loopback，
        # 演示机只有耳机、或回环被会议软件独占时，抛出去就是"桌宠起不来"。
        # 这里打一行 WARN 后退回 auto（auto 会再试一次回环，失败才落到麦克风），
        # 不静默：日志有 WARN，界面上设备标签会变成「麦克风」。
        try:
            mic = _pick_loopback(cfg.device)
            _ = mic.name                      # 触发一次属性，早点发现设备其实不可用
            return mic, "回环"
        except Exception as exc:  # noqa: BLE001
            print(f"[mic] [WARN] 回环不可用（{exc}），--source loopback 退回 auto", flush=True)
            src = "auto"
    # auto：先试回环，失败退回麦克风（回环在部分机器上会抛 RuntimeError）
    try:
        mic = _pick_loopback(cfg.device)
        # 触发一次取属性，能更早发现"设备其实不可用"
        _ = mic.name
        return mic, "回环"
    except Exception as exc:  # noqa: BLE001
        print(f"[mic] 回环不可用（{exc}），退回麦克风", flush=True)
        mic = _pick_mic(cfg.device)
        return mic, "麦克风"


class MicVad:
    """常开监听：读麦克风 → Silero VAD → 切句 → 回调。

    `tick()` 是给测试用的单步接口：喂一段 float32，返回这一轮切出来的片段。
    真实运行走 `stream()`，它只负责循环。
    """

    def __init__(self, cfg: MicConfig | None = None) -> None:
        import sherpa_onnx as so

        self.cfg = cfg or MicConfig()
        model = Path(self.cfg.vad_model)
        if not model.exists():
            raise FileNotFoundError(
                f"找不到 VAD 模型 {model}\n"
                "下载：curl -L -o silero_vad.onnx "
                "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx"
            )
        vcfg = so.VadModelConfig()
        vcfg.silero_vad.model = str(model)
        vcfg.silero_vad.threshold = self.cfg.threshold
        vcfg.silero_vad.min_silence_duration = self.cfg.min_silence_s
        vcfg.silero_vad.min_speech_duration = self.cfg.min_speech_s
        vcfg.silero_vad.max_speech_duration = self.cfg.max_speech_s
        vcfg.sample_rate = self.cfg.sample_rate
        vcfg.num_threads = 1
        self._vad = so.VoiceActivityDetector(vcfg, buffer_size_in_seconds=60)
        self._t0 = time.monotonic()
        self._pos = 0                      # 已喂进去的样本数（时间戳用它，不用墙钟）
        self.stats = {"blocks": 0, "voiced_blocks": 0, "utterances": 0, "skipped_quiet": 0}

    # ---------------------------------------------------------------- 单步
    def tick(self, block_f32: np.ndarray) -> list[Utterance]:
        """喂一个 block（float32 [-1,1]），返回本轮切出的完整句子。"""
        if block_f32.ndim > 1:
            block_f32 = block_f32.reshape(-1)
        self.stats["blocks"] += 1
        pcm16 = np.clip(block_f32 * 32767.0, -32768, 32767).astype(np.int16)
        if dbfs(pcm16) > self.cfg.silence_dbfs:
            self.stats["voiced_blocks"] += 1
        self._vad.accept_waveform(block_f32.astype(np.float32))
        self._pos += block_f32.size

        out: list[Utterance] = []
        while not self._vad.empty():
            seg = self._vad.front
            # 必须在 pop() 之前读 samples：pop 会把底层缓冲清掉，之后再读是空数组
            # （这个坑踩过——切句数为 0，但 voiced_blocks 正常，看着像 VAD 没触发）
            samples = np.asarray(seg.samples, dtype=np.float32)
            self._vad.pop()
            if samples.size == 0:
                continue
            seg16 = np.clip(samples * 32767.0, -32768, 32767).astype(np.int16)
            level = dbfs(seg16)
            t_end = self._pos / self.cfg.sample_rate
            t_start = max(0.0, t_end - samples.size / self.cfg.sample_rate)
            if level <= self.cfg.silence_dbfs:
                self.stats["skipped_quiet"] += 1
                continue
            self.stats["utterances"] += 1
            out.append(Utterance(
                pcm=seg16, t_start=round(t_start, 2), t_end=round(t_end, 2),
                rms_dbfs=level, speech_s=round(samples.size / self.cfg.sample_rate, 2),
            ))
        return out

    # ---------------------------------------------------------------- 主循环
    def stream(self, on_utterance: Callable[[Utterance], None],
               stop: Callable[[], bool] | None = None,
               on_block: Callable[[int, float, float], None] | None = None) -> None:
        """阻塞式常开监听。`stop()` 返回 True 或 Ctrl+C 时退出。

        `on_block(序号, 已运行秒数, 本块 RMS dBFS)` —— 回调里给电平，是因为
        可视化探针需要画电平条，而 stream() 不把原始块交出去（避免外部误用）。
        """
        mic, label = resolve_source(self.cfg)
        self.source_label = label
        self.device_name = mic.name          # 上层要报"现在在哪条源上"，见 mic_cue.audio_device
        print(f"[mic] 使用录音设备（{label}）：{mic.name}", flush=True)
        chunk = int(self.cfg.sample_rate * self.cfg.block_ms / 1000)
        self._t0 = time.monotonic()
        n = 0
        with mic.recorder(samplerate=self.cfg.sample_rate, channels=1, blocksize=chunk) as rec:
            while not (stop and stop()):
                data = rec.record(numframes=chunk)
                for utt in self.tick(data):
                    on_utterance(utt)
                n += 1
                if on_block:
                    # record() 给的是 float32（±1.0），单位换算统一走 block_dbfs()，
                    # 别再直接喂 dbfs()（那会低 ~90 dB，见 block_dbfs 的 docstring）。
                    on_block(n, time.monotonic() - self._t0, block_dbfs(data))


def demo_pcm(seconds: float = 1.0, freq: float = 220.0) -> np.ndarray:
    """造一段测试音频（只在自测里用，不参与生产）。"""
    t = np.arange(int(SR * seconds)) / SR
    return (0.2 * np.sin(2 * np.pi * freq * t)).astype(np.float32)
