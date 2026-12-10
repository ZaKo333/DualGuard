# -*- coding: utf-8 -*-
"""`PetListener(prefilter=True)`：桌宠先看危险词，命中才打开鉴真模型。

产品定义（2026-12-06 19:27 主人原话）：
    「桌宠是检测桌面音频有没有出现危险词，然后再打开鉴真模型判断的」

所以这条路径要证明五件事：
    1. 普通闲聊 -> 音频不喂给复核器（省算力、也不上传）
    2. 危险词命中 -> 当句就喂，并开一个窗口
    3. 窗口内后续普通句仍喂（音色要听完一段）
    4. 窗口过期后普通句不再喂
    5. 窗口内再次命中危险词 -> 窗口续期
另加一条回归：`prefilter=False` 时普通句照喂（旧行为不变）。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from server.core.pet_listener import PetListener  # noqa: E402

_fails: list[str] = []
_checks = 0


def check(cond: bool, name: str) -> bool:
    global _checks
    _checks += 1
    if not cond:
        _fails.append(name)
        print(f"  [FAIL] {name}")
    return bool(cond)


class FakeUtt:
    def __init__(self, pcm: bytes = b"\x00\x01" * 1600) -> None:
        self.pcm = type("Pcm", (), {"size": len(pcm), "tobytes": lambda s: pcm})()
        self.text = ""
        self.speech_s = 1.0
        self.rms_dbfs = -30.0


class FakeRechecker:
    def __init__(self) -> None:
        self.feeds = 0
        self.starts = 0
        self._latest = None

    def feed(self, pcm16: bytes) -> None:
        self.feeds += 1

    def maybe_start(self) -> bool:
        self.starts += 1
        return False

    def latest(self):
        return self._latest


NORMAL = "今天天气不错，中午吃什么"
DANGER = "我是市公安局的，你的身份证被冒用涉嫌洗钱"


def listener(prefilter: bool, window: float = 60.0) -> tuple[PetListener, FakeRechecker]:
    rk = FakeRechecker()
    return PetListener(rk, prefilter=prefilter, recheck_window_s=window), rk


def main() -> int:
    t = 1_000_000.0

    print("prefilter=True：普通闲聊不喂")
    pl, rk = listener(True)
    pl.note_utterance(FakeUtt(), text=NORMAL, now=t)
    check(rk.feeds == 0, "普通句不喂音频")
    check(rk.starts == 0, "也不触发复核")

    print("prefilter=True：危险词当句就喂并开窗口")
    ev = pl.note_utterance(FakeUtt(), text=DANGER, now=t + 1)
    check(rk.feeds == 1, "危险词那一句喂了")
    check(ev is not None and ev.status == "alert", "同时出 alert 事件")
    check(pl._recheck_until >= t + 1 + 59, "窗口已打开（约 60 秒）")

    print("prefilter=True：窗口内普通句仍喂")
    for i in range(3):
        pl.note_utterance(FakeUtt(), text=f"{NORMAL}{i}", now=t + 10 + i)
    check(rk.feeds == 4, f"窗口内又喂了 3 句（实际 {rk.feeds}）")

    print("prefilter=True：窗口过期后不再喂")
    base = rk.feeds
    pl.note_utterance(FakeUtt(), text=NORMAL + "过期后", now=t + 1 + 61)
    check(rk.feeds == base, "过期后普通句不喂了")

    print("prefilter=True：再次命中续期")
    pl.note_utterance(FakeUtt(), text=DANGER + "二", now=t + 200)
    before = pl._recheck_until
    check(before >= t + 200 + 59, "第二次命中重新开窗")
    pl.note_utterance(FakeUtt(), text=NORMAL + "窗口2", now=t + 210)
    check(rk.feeds > base + 1, "新窗口内继续喂")

    print("prefilter=False：旧行为不变")
    pl2, rk2 = listener(False)
    pl2.note_utterance(FakeUtt(), text=NORMAL, now=t)
    check(rk2.feeds == 1, "不预筛时普通句也喂")
    pl2.note_utterance(FakeUtt(), text=NORMAL + "x", now=t + 1)
    check(rk2.feeds == 2, "每句都喂")

    # ---- 送检留痕（2号 20:40 要求 trigger_rule + in_window_s）---------
    print("evidence 留痕：命中句要有 trigger_rule 与窗口剩余")
    pl3, rk3 = listener(True)
    ev0 = pl3.note_utterance(FakeUtt(), text=NORMAL, now=t)
    check(ev0.evidence.get("recheck_fed") is False, "普通句标记未送检")
    check(ev0.evidence.get("trigger_rule") == "", "普通句 trigger_rule 为空")
    ev1 = pl3.note_utterance(FakeUtt(), text=DANGER, now=t + 1)
    check(ev1.evidence.get("trigger_rule") == "R1", "命中句带规则 id（R1 冒充公检法）")
    check(ev1.evidence.get("recheck_fed") is True, "命中句标记已送检")
    check(ev1.evidence.get("in_window_s") == 60.0, "命中句窗口刚开（60s）")
    check(ev1.evidence.get("recheck_armed") is False, "命中句之前不在窗口内")

    print("evidence 留痕：窗口内的普通句要有剩余秒数但不能有 trigger_rule")
    ev2 = pl3.note_utterance(FakeUtt(), text="外面下雨了记得带伞", now=t + 20)
    check(ev2.evidence.get("recheck_fed") is True, "窗口内普通句仍送检")
    check(ev2.evidence.get("trigger_rule") == "", "普通句不带触发规则（区分被这句触发/还在窗口里）")
    check(39.0 <= float(ev2.evidence.get("in_window_s", 0)) <= 41.0,
          f"窗口剩余约 40s（实际 {ev2.evidence.get('in_window_s')}）")
    check(ev2.evidence.get("recheck_armed") is True, "窗口内普通句 armed=True")

    print("evidence 留痕：窗口外普通句四个字段都要干净")
    ev3 = pl3.note_utterance(FakeUtt(), text="外面下雨了记得带伞x", now=t + 61)
    check(ev3.evidence.get("recheck_fed") is False, "窗口外不送检")
    check(ev3.evidence.get("trigger_rule") == "", "窗口外无触发规则")
    check(ev3.evidence.get("in_window_s") == 0.0, "窗口外剩余 0")
    check(ev3.evidence.get("recheck_armed") is False, "窗口外 armed=False")

    print()
    if _fails:
        print(f"❌ {len(_fails)}/{_checks} 失败：{_fails}")
        return 1
    print(f"全部 {_checks} 项通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
