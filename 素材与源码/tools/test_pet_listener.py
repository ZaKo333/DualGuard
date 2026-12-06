"""桌宠 P2（`server/core/pet_listener.py`）的确定性测试：不需要麦克风、不需要上游。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np

from server.core.pet_listener import MESSAGE_MAX, STATUSES, PetListener, normalize_text

PASS = FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [ok] {name}")
    else:
        FAIL += 1
        print(f"  [XX] {name}  {detail}")


class FakeUtt:
    def __init__(self, pcm: np.ndarray, text: str, speech_s: float = 1.0) -> None:
        self.pcm = pcm
        self.text = text
        self.speech_s = speech_s


class FakeRechecker:
    """可控的复核器：feed/maybe_start 记账，latest 由测试摆。"""

    def __init__(self) -> None:
        self.fed = []
        self.starts = 0
        self.buffered_s = 0.0
        self._latest = None

    def feed(self, pcm16: bytes) -> None:
        self.fed.append(len(pcm16))
        self.buffered_s = round(self.buffered_s + len(pcm16) / 32000.0, 2)

    def maybe_start(self) -> bool:
        self.starts += 1
        return True

    def latest(self):
        return self._latest

    def push(self, round_id: int, p: float) -> None:
        self._latest = {"round_id": round_id, "p_fake": p}


def main() -> int:
    pcm = (np.zeros(16000, dtype=np.int16))

    print("\n== 文本归一化 ==")
    check("去标点空白", normalize_text(" 你好，。！ 世界 ") == "你好世界")
    check("全角/半角标点都去", normalize_text("「测试」…（一）") == "测试一")
    check("空文本", normalize_text("   ") == "")

    print("\n== 一句话 → thinking 事件 ==")
    rk = FakeRechecker()
    evs = []
    pl = PetListener(rk, on_event=evs.append)
    e = pl.note_utterance(FakeUtt(pcm, "你好"), now=100.0)
    check("状态是 thinking", e is not None and e.status == "thinking", str(e))
    check("音频被喂进去", rk.fed and rk.fed[-1] == pcm.nbytes)
    check("触发了 maybe_start", rk.starts == 1)
    check("回调也被调用", len(evs) == 1)
    d = e.to_dict()
    check("字段齐全", set(d) == {"status", "message", "message_level", "evidence", "ts"}, str(d.keys()))
    check("status 属于六态", d["status"] in STATUSES)
    check("message ≤24 字", len(d["message"]) <= MESSAGE_MAX, d["message"])
    check("evidence 带文本", d["evidence"].get("text") == "你好")

    print("\n== 重复文本去重（3 秒内）==")
    e2 = pl.note_utterance(FakeUtt(pcm, "你好。"), now=101.0)      # 只差标点
    check("同文本不产事件", e2 is None)
    check("但音频照喂", rk.fed[-1] == pcm.nbytes)
    e3 = pl.note_utterance(FakeUtt(pcm, "你好"), now=105.0)        # 超过 3 秒
    check("超窗口重新产事件", e3 is not None and e3.status == "thinking")

    print("\n== 空文本 → error ==")
    e4 = pl.note_utterance(FakeUtt(pcm, "   "), now=110.0)
    check("状态 error", e4 is not None and e4.status == "error")
    check("级别 warn", e4.message_level == "warn")

    print("\n== 复核结果 → 结论 ==")
    pl = PetListener(rk, alert_keep_s=6.0, ai_threshold=0.80)
    pl.note_utterance(FakeUtt(pcm, "第一句"), now=200.0)
    check("还没结果时 poll 无事件", pl.poll(now=200.5) is None)

    rk.push(1, 0.12)
    v = pl.poll(now=201.0)
    check("低分 → listening", v is not None and v.status == "listening", str(v))
    check("低分消息是人话", v.message == "这句是真人说的", v.message)
    check("evidence 带 voice_p", v.evidence.get("voice_p") == 0.12)

    pl.note_utterance(FakeUtt(pcm, "第二句"), now=203.0)
    rk.push(2, 0.93)
    a = pl.poll(now=204.0)
    check("高分 → alert", a is not None and a.status == "alert", str(a))
    check("级别 danger", a.message_level == "danger")
    check("message ≤24 字", len(a.message) <= MESSAGE_MAX, a.message)

    print("\n== 告警保持与回落 ==")
    check("保持期内不回落", pl.poll(now=205.0) is None)
    back = pl.poll(now=211.0)
    check("6 秒后回 listening", back is not None and back.status == "listening", str(back))

    print("\n== thinking 超时 ==")
    pl2 = PetListener(FakeRechecker(), thinking_timeout_s=8.0)
    pl2.note_utterance(FakeUtt(pcm, "没有结论的一句"), now=300.0)
    check("未超时无事件", pl2.poll(now=305.0) is None)
    t = pl2.poll(now=309.0)
    check("超时 → listening + 说明", t is not None and t.status == "listening" and t.evidence.get("reason") == "timeout")

    print("\n== 没有复核器也不能崩 ==")
    pl3 = PetListener(None)
    e5 = pl3.note_utterance(FakeUtt(pcm, "只有 ASR"), now=400.0)
    check("仍能产 thinking", e5 is not None and e5.status == "thinking")
    check("poll 不抛", pl3.poll(now=401.0) is None)

    print("\n== point: NaN / 字符串分数被忽略 ==")
    rk2 = FakeRechecker()
    pl4 = PetListener(rk2)
    pl4.note_utterance(FakeUtt(pcm, "脏分数"), now=500.0)
    rk2._latest = {"round_id": 9, "p_fake": float("nan")}
    check("NaN 不出结论", pl4.poll(now=501.0) is None)
    rk2._latest = {"round_id": 9, "p_fake": "0.9"}
    check("字符串不出结论", pl4.poll(now=502.0) is None)

    print("\n== poll 必须驱动复核器开轮 ==")
    # 真机踩过：只 feed 不 maybe_start，轮次永远跑不起来、thinking 必然超时，
    # 而 stats.runs 又是 0，看着像"麦克风没声音"。
    rk3 = FakeRechecker()
    pl5 = PetListener(rk3)
    pl5.note_utterance(FakeUtt(pcm, "驱动测试"), now=600.0)
    before = rk3.starts
    pl5.poll(now=600.5)
    check("poll 调了一次 maybe_start", rk3.starts == before + 1, f"starts={rk3.starts}")
    pl5.poll(now=601.0)
    check("之后继续驱动", rk3.starts == before + 2, f"starts={rk3.starts}")

    print(f"\n结果：{PASS} 通过 / {FAIL} 失败")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
