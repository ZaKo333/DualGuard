# -*- coding: utf-8 -*-
"""`mic_vad` 的电平单位回归（2026-12-09 2号 报的 -90 dB 事故）。

事故：`stream()` 把 soundcard 的 float32（±1.0）直接喂给 `dbfs()`，而 `dbfs()` 按
int16（±32768）除 → 每块系统性低约 90 dB。后果不是"数字难看"，而是下游
`SourceSwitcher.feed(lvl > silence_dbfs)` 永远判"没声"：静音 6 秒就切麦克风、
试听回环永远 probe_failed。

这组用例不需要麦克风/扬声器，跑在 CI 里几十毫秒。
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.core import mic_vad  # noqa: E402

ok = 0
bad = 0


def check(cond: bool, name: str, extra: str = "") -> None:
    global ok, bad
    if cond:
        ok += 1
        print(f"  [ok] {name}")
    else:
        bad += 1
        print(f"  [xx] {name}  {extra}")


def _tone(amp: float, n: int = 2048, freq: float = 220.0) -> np.ndarray:
    t = np.arange(n) / 16000.0
    return (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def main() -> int:
    print("== 1. float32 块的 RMS 换算是对的 ==")
    a = _tone(0.4)                       # 正弦 RMS = 0.4/√2 ≈ 0.283 → -11.0 dBFS
    got = mic_vad.block_dbfs(a)
    check(abs(got - (-11.0)) <= 0.3, "0.4 幅度正弦 → ≈ -11.0 dBFS", f"got {got}")
    got_small = mic_vad.block_dbfs(_tone(0.02))   # RMS 0.0141 → -37.0
    check(abs(got_small - (-37.0)) <= 0.5,
          "0.02 幅度 → ≈ -37 dBFS（小声也要分得开）", f"got {got_small}")

    print("== 2. 与事故前的错法差 ≈ 90 dB（把 bug 类型钉住）==")
    wrong = mic_vad.dbfs(_tone(0.4))     # 老代码就是这么调的
    right = mic_vad.block_dbfs(_tone(0.4))
    check(right - wrong > 80.0, "block_dbfs 比直接喂 float32 高 >80 dB",
          f"wrong={wrong} right={right}")

    print("== 3. 边界：静音 / 削波 / 空块 ==")
    check(mic_vad.block_dbfs(np.zeros(2048, dtype=np.float32)) == -120.0, "全零 → -120")
    check(mic_vad.block_dbfs(np.zeros(0, dtype=np.float32)) == -120.0, "空块 → -120")
    loud = mic_vad.block_dbfs(np.ones(2048, dtype=np.float32))   # ±1.0 满幅
    check(abs(loud - 0.0) <= 0.1, "满幅 ±1.0 → ≈ 0 dBFS（不溢出、不为正）", f"got {loud}")
    over = mic_vad.block_dbfs(np.full(256, 3.0, dtype=np.float32))
    check(over <= 0.1, "超幅输入被裁剪，不会算出正的 dBFS", f"got {over}")

    print("== 4. 门限语义：-50 dBFS 这条线现在分得开真人语音与静音 ==")
    speech = mic_vad.block_dbfs(_tone(0.05))     # ≈ -34 dBFS，像正常说话
    silence = mic_vad.block_dbfs(np.zeros(1024, dtype=np.float32))
    check(speech > -50.0, "正常语音高于 -50 门限", f"speech={speech}")
    check(silence <= -50.0, "静音低于 -50 门限", f"silence={silence}")

    print(f"\n== {ok} 通过 / {bad} 失败 ==")
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
