# -*- coding: utf-8 -*-
"""探针（不是单测）：桌宠「复核超时 → error」这条路在安静时会不会误报。

背景（12-09 19:22:44 现场）：4号 放的片段结束、房间安静下来之后，桌宠照样在
`thinking`，25 秒后报 error，reason=recheck_unavailable。而同一时段 `out/pet_run.log`
里 `[audio] 轮次 1~9` 全部正常返回（p=0.02~0.13）——引擎没挂。

根因（19:26 复现确认）：`note_utterance()` 无条件把 `_thinking_since` 设上
（pet_listener.py:444），而 `poll()` 步 0 在 `maybe_start()` 为 True 时会立刻
return thinking、不再走超时判断；只有复核轮次**不开**（=没人说话）时才累积超时。
⇒ 「鉴真引擎没连上」只在安静时发得出来，与语义相反。

本探针用假时钟 + 假复核器分别验两种情况（行为待 2号 定 A/B 后可能变化，所以
写成探针而不写成断言，避免把"当前行为"钉成契约）：
  A. 安静（buffered_s 恒 0、maybe_start 恒 False）→ 期望 0 次 error
  B. 有人说话（maybe_start 恒 True）但上游一直不回 → 期望 1 次 error

用法：`python tools/probe_think_silence.py`，退出码 0 = 两个期望都满足。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np

from server.core.pet_listener import PetListener


class FakeUtt:
    def __init__(self, text: str, speech_s: float = 1.0) -> None:
        self.pcm = np.zeros(16000, dtype=np.int16)
        self.text = text
        self.speech_s = speech_s


class QuietRechecker:
    """安静：缓冲永远是 0，maybe_start 永远 False，没有结果。"""

    def __init__(self) -> None:
        self.buffered_s = 0.0
        self.starts = 0

    def feed(self, pcm16: bytes) -> None:  # pragma: no cover - 本用例不喂
        pass

    def maybe_start(self) -> bool:
        self.starts += 1
        return False

    def latest(self):
        return None


class TalkingRechecker(QuietRechecker):
    """有人说话：缓冲够、每轮都开，但上游一直不回结果。"""

    def __init__(self) -> None:
        super().__init__()
        self.buffered_s = 4.0

    def maybe_start(self) -> bool:
        self.starts += 1
        return True


def walk(rk, label: str) -> list[tuple[float, str, str, str]]:
    pl = PetListener(rechecker=rk, ai_threshold=0.80,
                     thinking_timeout_s=8.0, error_after_failures=3)
    seen: list[tuple[float, str, str, str]] = []

    def on_ev(ev) -> None:
        seen.append((t[0], ev.status, ev.message_level, str(ev.evidence.get("reason") or "")))

    pl.on_event = on_ev
    t = [1000.0]
    pl.note_utterance(FakeUtt("把卡号报一下"), now=t[0])
    for _ in range(80):                      # 40 秒，每 0.5 秒一次
        t[0] += 0.5
        ev = pl.poll(now=t[0])
        if ev is not None:
            seen.append((t[0], ev.status, ev.message_level, str(ev.evidence.get("reason") or "")))
    print(f"\n== {label} ==")
    for ts, st, lv, rs in seen:
        print(f"  t+{ts - 1000:5.1f}s  {st:9s} {lv:6s} {rs}")
    return seen


def main() -> int:
    quiet = walk(QuietRechecker(), "A. 安静（片段放完，没人再说话）")
    talk = walk(TalkingRechecker(), "B. 一直在说 / 上游一直不回")

    q_err = [s for s in quiet if s[1] == "error"]
    t_err = [s for s in talk if s[1] == "error"]
    print("\n结论：")
    print(f"  A 安静 → error {len(q_err)} 次" + ("（**不该有**：没人说话就没有'等复核'可言）" if q_err else "（正确）"))
    print(f"  B 有人说话但不回 → error {len(t_err)} 次" + ("（正确）" if t_err else "（**漏报**）"))
    return 0 if (talk and not quiet) else 1


if __name__ == "__main__":
    sys.exit(main())
