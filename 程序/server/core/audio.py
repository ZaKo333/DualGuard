"""音频通道：链路完整性度量 + 变声判定占位。

今天只做"链路对不对"：RMS、峰值、削波率、谱平坦度、有效语音占比。
这些数字证明服务端收到的 PCM 是完整、不变形、电平合理的——这是后续挂
LFCC+CQT→LCNN 的前提。真伪分数在 P1 接入前一律返回 None，
绝不返回 0（0 会被 UI 误读成"真人"）。
"""

from __future__ import annotations

from collections import deque

import numpy as np

SR = 16000

# 低于这条线就是「数字静音」：不只是没人说话，而是设备给的是全零样本。
# 2026-12-13 现场：浏览器默认麦克风是 Steam Streaming Microphone（虚拟设备），
# 采出来正好 -180.0 dBFS / rms 0.000，而默认扬声器回环是 -17.8 dBFS 有声音。
SILENT_DBFS = -90.0


class AudioStream:
    def __init__(self, sr: int = SR, window_s: float = 2.0):
        self.sr = sr
        self.window_s = window_s
        self._buf = np.zeros(0, dtype=np.float32)
        self.max_len = int(sr * window_s)
        self.chunks = 0
        self.samples = 0
        self.clipped = 0
        self.silent_chunks = 0
        self._rms_hist: deque[float] = deque(maxlen=8)

    def push(self, pcm16: bytes) -> None:
        x = np.frombuffer(pcm16, dtype="<i2").astype(np.float32) / 32768.0
        if x.size == 0:
            return
        self.chunks += 1
        self.samples += x.size
        self.clipped += int(np.count_nonzero(np.abs(x) >= 0.999))
        rms = float(np.sqrt(np.mean(x * x)) + 1e-12)
        self._rms_hist.append(rms)
        if rms < 1e-3:
            self.silent_chunks += 1
        self._buf = np.concatenate([self._buf, x])[-self.max_len :]

    @property
    def ready(self) -> bool:
        return self._buf.size >= self.max_len

    def probe(self) -> dict:
        """链路体检（每包都能算，开销 <1ms）。"""
        x = self._buf
        if x.size == 0:
            return {"backend": "off", "p_fake": None, "note": "无音频数据"}
        peak = float(np.max(np.abs(x)))
        rms = float(np.sqrt(np.mean(x * x)) + 1e-12)
        dbfs = 20 * np.log10(max(rms, 1e-9))
        clip_ratio = self.clipped / max(1, self.samples)

        flat = None
        if x.size >= 512:
            spec = np.abs(np.fft.rfft(x * np.hanning(x.size))) + 1e-12
            flat = float(np.exp(np.mean(np.log(spec))) / np.mean(spec))

        voice_ratio = 0.0
        if self._rms_hist:
            thr = max(1e-3, float(np.mean(self._rms_hist)) * 0.5)
            voice_ratio = float(np.mean([r > thr for r in self._rms_hist]))

        return {
            "backend": "off",
            "p_fake": None,  # P1 才填；现在诚实地说"没接入"
            "note": "音频模型未接入，仅上报链路指标",
            "level_dbfs": round(float(dbfs), 1),
            "peak": round(peak, 4),
            "clip_ratio": round(clip_ratio, 5),
            "flatness": None if flat is None else round(flat, 4),
            "voice_ratio": round(voice_ratio, 2),
            "buffered_s": round(x.size / self.sr, 2),
            "silent_input": bool(float(dbfs) <= SILENT_DBFS),
            "ready": self.ready,
        }


def overlay_recheck(probe: dict, info: dict | None) -> dict:
    """把音频复核器的真实状态叠到链路体检结果上。

    2026-12-13：页面那张「语音通道」卡的 backend 原本是 `AudioStream.probe()` 里写死的
    "off"，所以复核器明明在跑（`/api/model-info` 的 `audio.available=true`），卡片却一直
    说「音频模型未接入」——主人对着截图问"为什么没接入"。显示层不能撒谎，这里按复核器的
    真实状态改写 backend/note，同时保留 `backend_name`（remote/on 这类真名）供排查。

    `available` 为真时 backend 写成 "recheck"（和脸部的 `face_backend=recheck` 同一套词），
    页面据此显示「语音复核」而不是一串实现名。
    """
    if not probe or info is None:
        return probe
    probe["backend_name"] = str(info.get("backend") or "off")
    probe["available"] = bool(info.get("available"))
    if probe["available"]:
        probe["backend"] = "recheck"
        probe["note"] = "语音复核在跑：有声音才出分"
    else:
        probe["backend"] = "off"
        probe["note"] = str(info.get("reason") or "音频复核不可用")
    if probe.get("silent_input"):
        # 设备给的是全零：先说清"没声音"，别让人以为是模型坏了
        probe["note"] = (
            "收到的是数字静音（%.0f dBFS）：音源像是虚拟设备，"
            "改用桌面回环(loopback)或换真实麦克风" % float(probe.get("level_dbfs") or 0.0)
        )
    return probe
