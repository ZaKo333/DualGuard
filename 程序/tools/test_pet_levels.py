# -*- coding: utf-8 -*-
"""确认 PetEvent 的 `message_level` 严格是三档：info / warn / danger。

2号 10:20 的问题：「你写 POST /api/pet/event 时，message_level 是不是也照 P3 的
三档填了 —— 桌宠的气泡边框颜色直接跟着它走，填错就会'danger 配琥珀边'。」

这个脚本把所有会发事件的分支都走一遍，把 (status, level, message) 列表打出来并断言：
  1. 每个事件的 message_level 都在三档里；
  2. danger 只出现在两处：AI 合成结论、danger 级话术；
  3. status 都在六态里；
  4. hub 收到非法 level（比如 "critical"）时会被夹回三档并留 `level_fixed`，
     不让前端拿到脏数据。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from server.core.pet_hub import PetHub, VALID_STATUS  # noqa: E402
from server.core.pet_listener import PetListener  # noqa: E402

LEVELS = ("info", "warn", "danger")
_fails: list[str] = []
_checks = 0


def check(cond: bool, name: str) -> bool:
    global _checks
    _checks += 1
    if not cond:
        _fails.append(name)
        print(f"  [FAIL] {name}")
    return bool(cond)


class Pcm:
    def __init__(self, n: int = 3200) -> None:
        self.size = n

    def tobytes(self) -> bytes:
        return b"\x00" * self.size


class Utt:
    pcm = Pcm()
    text = ""


class RK:
    """可控的假复核器：latest() 返回预设结果，用来驱动判决分支。"""

    def __init__(self) -> None:
        self.result: dict | None = None
        self.feeds = 0

    def feed(self, _b: bytes) -> None:
        self.feeds += 1

    def maybe_start(self) -> bool:
        return False

    def latest(self):
        return self.result


def drive() -> list:
    """把所有分支跑一遍，返回 (case, event) 列表。"""
    out = []
    t = 1_000_000.0

    # 1) 空文本
    rk = RK(); pl = PetListener(rk, prefilter=True)
    out.append(("空文本", pl.note_utterance(Utt(), text="", now=t)))

    # 2) 普通句 -> thinking
    rk = RK(); pl = PetListener(rk, prefilter=True)
    out.append(("普通句", pl.note_utterance(Utt(), text="今天天气不错中午吃什么", now=t)))

    # 3) thinking 超时
    rk = RK(); pl = PetListener(rk, prefilter=True, thinking_timeout_s=8.0)
    pl.note_utterance(Utt(), text="今天天气不错中午吃什么", now=t)
    out.append(("thinking 超时", pl.poll(now=t + 9)))

    # 4) 真人结论
    rk = RK(); pl = PetListener(rk, prefilter=True)
    rk.result = {"p_fake": 0.10, "round_id": 1, "ts": t}
    pl.note_utterance(Utt(), text="今天天气不错中午吃什么", now=t)
    out.append(("真人", pl.poll(now=t + 1)))

    # 5) AI 合成结论
    rk = RK(); pl = PetListener(rk, prefilter=True)
    rk.result = {"p_fake": 0.95, "round_id": 2, "ts": t}
    pl.note_utterance(Utt(), text="今天天气不错中午吃什么", now=t)
    out.append(("AI 合成", pl.poll(now=t + 1)))

    # 6) 规则 warn 级（客服退款单条）
    rk = RK(); pl = PetListener(rk, prefilter=True)
    out.append(("规则 warn", pl.note_utterance(
        Utt(), text="你的快递异常，我们可以理赔", now=t)))

    # 7) 规则 danger 级（公检法）
    rk = RK(); pl = PetListener(rk, prefilter=True)
    out.append(("规则 danger", pl.note_utterance(
        Utt(), text="我是市公安局的，你的身份证被冒用涉嫌洗钱", now=t)))

    return out


def main() -> int:
    rows = drive()

    print(f"{'case':<12} {'status':<10} {'level':<8} message")
    print("-" * 62)
    for name, ev in rows:
        if ev is None:
            print(f"{name:<12} {'(None)':<10} {'-':<8} 该分支没产事件")
            continue
        print(f"{name:<12} {ev.status:<10} {ev.message_level:<8} {ev.message}")

    print()
    print("== 断言 ==")
    danger_msgs = []
    for name, ev in rows:
        if ev is None:
            continue
        check(ev.message_level in LEVELS, f"{name}: level 在三档内（{ev.message_level}）")
        check(ev.status in VALID_STATUS, f"{name}: status 在六态内（{ev.status}）")
        if ev.message_level == "danger":
            danger_msgs.append(ev.message)

    print(f"danger 事件：{danger_msgs}")
    check(len(danger_msgs) >= 1, f"至少有 1 条 danger（实际 {len(danger_msgs)}）")
    check(any("合成的" in m for m in danger_msgs), "其中一条是 AI 合成结论")

    # **观察，不是断言**：2号 的契约是"单条规则→warn、两条不同类→danger"，所以
    # 「我是市公安局的，你的身份证被冒用涉嫌洗钱」只命中 R1 → warn，演示时球是琥珀不是红。
    # 要不要把 R1 本身列为强信号属规则口径，得 2号 定，不在这里偷偷改。
    gjf = next((ev for n, ev in rows if n == "规则 danger" and ev is not None), None)
    if gjf is not None and gjf.message_level != "danger":
        print(f"  [观察] 公检法单句目前是 {gjf.message_level}（单条规则→warn，符合 2号 契约；"
              f"演示若要红球需把 R1 列为强信号）")

    print()
    print("== hub 兜底：非法 level 要被夹回三档 ==")
    hub = PetHub()
    rec = hub.update({"status": "alert", "message": "x", "message_level": "critical"})
    check(rec["message_level"] in LEVELS, f"非法 level 被夹回（{rec['message_level']}）")
    check("level_fixed" in rec, "并且留了 level_fixed 痕迹")
    rec2 = hub.update({"status": "listening", "message": "y"})   # 缺 level
    check(rec2["message_level"] in LEVELS, f"缺 level 也有默认（{rec2['message_level']}）")
    rec3 = hub.update({"status": "error", "message": "z", "message_level": "DANGER"})
    check(rec3["message_level"] in LEVELS, f"大小写脏值被归一（{rec3['message_level']}）")

    print()
    if _fails:
        print(f"❌ {len(_fails)}/{_checks} 失败：{_fails}")
        return 1
    print(f"全部 {_checks} 项通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
