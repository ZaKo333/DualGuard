"""SenseVoice 本地 ASR（`sherpa-onnx` 的 onnx 推理，不碰 torch、不联网）。

为什么是 SenseVoice 而不是 whisper：
    * 中文短句准，标点自带（`use_itn=True` 会补数字/标点）；
    * int8 模型 228MB，CPU 单句 ~0.15~0.4s（i7-14650HX 实测见 tools/probe_mic_asr.py）；
    * `sherpa-onnx` 已经装在 `shenying` 环境里（2.0.3），**不用新建环境、不会打乱 torch 版本**。

模型文件不在仓库里（228MB，git 不收），默认从 `_对话与产物/模型/asr/sensevoice/` 读，
可用环境变量 `SHENYING_ASR_DIR` 覆盖。缺文件时报清楚怎么下，不静默降级。
"""

from __future__ import annotations

import os
import time
from pathlib import Path

import numpy as np

SR = 16000
# 项目根：素材与源码/server/core/ 往上三级。模型放在项目根的 _对话与产物 下（不进 git）。
PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_DIR = PROJECT_ROOT / "_对话与产物" / "模型" / "asr" / "sensevoice"
MODEL_NAME = "model.int8.onnx"
TOKENS_NAME = "tokens.txt"


class AsrNotReady(RuntimeError):
    """模型缺失/加载失败。上层应当据此把桌宠切到 error 态，而不是假装听得懂。"""


class SenseVoiceAsr:
    """懒加载的单例式封装：第一次 `transcribe()` 才建 recognizer（约 1~2s）。"""

    def __init__(self, model_dir: str | Path | None = None, num_threads: int = 2,
                 language: str = "zh", use_itn: bool = True) -> None:
        d = Path(model_dir or os.getenv("SHENYING_ASR_DIR") or DEFAULT_DIR)
        self.model_dir = d
        self.model = d / MODEL_NAME
        self.tokens = d / TOKENS_NAME
        self.num_threads = num_threads
        self.language = language
        self.use_itn = use_itn
        self._rec = None
        self.load_ms: float = 0.0

    # ------------------------------------------------------------------ 内部
    def _ensure(self):
        if self._rec is not None:
            return self._rec
        if not self.model.exists() or not self.tokens.exists():
            raise AsrNotReady(
                f"SenseVoice 模型缺失：{self.model} / {self.tokens}\n"
                "下载（228MB，走镜像）：\n"
                "  curl -L -o model.int8.onnx "
                "https://hf-mirror.com/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/"
                "resolve/main/model.int8.onnx\n"
                "  curl -L -o tokens.txt "
                "https://hf-mirror.com/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/"
                "resolve/main/tokens.txt"
            )
        import sherpa_onnx as so

        t0 = time.monotonic()
        self._rec = so.OfflineRecognizer.from_sense_voice(
            model=str(self.model),
            tokens=str(self.tokens),
            num_threads=self.num_threads,
            use_itn=self.use_itn,
            language=self.language,
            debug=False,
        )
        self.load_ms = round((time.monotonic() - t0) * 1000.0, 1)
        return self._rec

    # ------------------------------------------------------------------ 对外
    @property
    def ready(self) -> bool:
        return self.model.exists() and self.tokens.exists()

    def warmup(self) -> float:
        """跑一段 0.3s 静音把 recognizer 建起来，返回加载耗时（ms）。"""
        self._ensure()
        self.transcribe(np.zeros(int(SR * 0.3), dtype=np.int16))
        return self.load_ms

    def transcribe(self, pcm_int16: np.ndarray) -> tuple[str, float]:
        """返回 (文本, 推理耗时 ms)。空音频返回 ("", 0)。"""
        if pcm_int16.size == 0:
            return "", 0.0
        rec = self._ensure()
        samples = pcm_int16.astype(np.float32) / 32768.0
        t0 = time.monotonic()
        stream = rec.create_stream()
        stream.accept_waveform(SR, samples)
        rec.decode_stream(stream)
        text = (stream.result.text or "").strip()
        return text, round((time.monotonic() - t0) * 1000.0, 1)
