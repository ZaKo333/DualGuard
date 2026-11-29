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
            "ready": self.ready,
        }
