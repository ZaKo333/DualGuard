"""P2 三条契约的回归测试（2号 2026-12-07 21:45 定案）。

三条都是"容易被后续改动悄悄破坏"的行为契约，所以单独一个文件钉住：

    P2-① 去重：同一段话**连续重复**才丢，且**升级优先**
         —— 按编辑距离判"同文本"（ASR 会差一两个字），不是逐字节相等；
            重复的那句若判级更高则放行，避免"复述+升级"被吃掉。
    P2-② 连续 3 次拿不到结论才报 error，前两次保持 thinking
         —— 一句没结论就喊断线，等于把上游抖动说成故障。
    P3-B 语义层只提级、**不单独报警**
         —— S1~S8 是"施压句式"，单句正常人的急躁话也能命中。

跑法：``python tools/test_p2_contract.py``（不需要麦克风、不需要上游）
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from server.core.pet_listener import PetListener, PetEvent  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, cond: bool, extra: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [ok] {name}")
    else:
        FAIL += 1
        print(f"  [XX] {name}  {extra}")


class Utt:
    def __init__(self, text: str):
        self.text = text
        self.pcm = b"\x00\x00" * 1600
        self.rms_dbfs = -30.0
        self.speech_s = 1.0
        self.t_start = 0.0
        self.t_end = 1.0


class FakeRechecker:
    """只会返回"还没结论"的复核器，用来测 P2-②；也能假装有结论。"""

    def __init__(self) -> None:
        self.runs = 0
        self._latest = None
        self.buffered_s = 0.0

    def feed(self, pcm, text=None, now=None) -> bool:
        self.runs += 1
        return True

    def maybe_start(self) -> bool:
        return False

    def latest(self):
        return self._latest

    def p_now(self):
        return None


def main() -> int:
    # ------------------------------------------------------------ P2-① 去重
    print("\n== P2-① 去重：连续重复才丢，且按编辑距离 ==")
    pl = PetListener(FakeRechecker(), dedup_s=3.0)
    a = pl.note_utterance(Utt("你好，我是市公安局的"), now=100.0)
    check("第一句出事件", a is not None)
    b = pl.note_utterance(Utt("你好，我是市公安局的"), now=101.0)
    check("完全重复 → 丢（None）", b is None)
    check("计数 +1", pl.snapshot()["dedup_dropped"] == 1, str(pl.snapshot()["dedup_dropped"]))
    # ASR 差一个字：归一化后仍很近 → 也应算重复
    c = pl.note_utterance(Utt("你好我是市公安局的"), now=101.8)
    check("差一两个字（标点/语气）→ 也丢", c is None, str(c and c.message))
    # 超过 dedup_s → 不再算重复
    d = pl.note_utterance(Utt("你好，我是市公安局的"), now=106.0)
    check("超过 dedup_s → 放行", d is not None)

    # 完全不同的句子不能被吞
    pl2 = PetListener(FakeRechecker(), dedup_s=3.0)
    pl2.note_utterance(Utt("你的账户涉嫌洗钱"), now=200.0)
    e = pl2.note_utterance(Utt("请把钱转到安全账户"), now=200.5)
    check("换了句子 → 放行（不误吞）", e is not None, str(e and e.message))

    # 升级优先：同一句重复但级别更高
    # 注意——判级是"文本的纯函数"，所以同一段文本不可能一次 warn 一次 danger。
    # 这一条真正防的是"判级将来引入上下文（如 LLM 复核、窗口累积）"后被去重吃掉，
    # 因此这里直接改内部状态来模拟"上一句是 none、这一句是 danger"。
    pl3 = PetListener(FakeRechecker(), dedup_s=3.0)
    pl3._last_text, pl3._last_text_ts, pl3._last_level = "你的账户涉嫌洗钱", 300.0, "none"
    f = pl3.note_utterance(Utt("你的账户涉嫌洗钱"), now=300.5)
    check("同文本但级别升高 → 放行（升级优先）", f is not None, str(f and f.message))

    # ------------------------------------------------- P2-② 连续 3 次才 error
    print("\n== P2-② 连续 3 次没结论才 error，前两次保持 thinking ==")
    pl4 = PetListener(FakeRechecker(), thinking_timeout_s=8.0, error_after_failures=3)
    pl4.note_utterance(Utt("测试一句"), now=400.0)
    t1 = pl4.poll(now=409.0)
    t2 = pl4.poll(now=418.0)
    t3 = pl4.poll(now=427.0)
    check("第 1 次 → thinking", t1 is not None and t1.status == "thinking")
    check("第 2 次 → thinking", t2 is not None and t2.status == "thinking")
    check("第 3 次 → error", t3 is not None and t3.status == "error", str(t3 and t3.status))
    check("error 的 level 是 warn", t3 is not None and t3.message_level == "warn")
    check("error 带原因", t3 is not None and t3.evidence.get("reason") == "recheck_unavailable")
    check("计数归零，不连喷", pl4.snapshot()["no_result_streak"] == 0)
    t4 = pl4.poll(now=436.0)
    check("再超时从 1 重新数（不是立刻又 error）",
          t4 is None or t4.status == "thinking", str(t4 and t4.status))

    # 阈值可配：2 次就报
    pl5 = PetListener(FakeRechecker(), thinking_timeout_s=8.0, error_after_failures=2)
    pl5.note_utterance(Utt("测试一句"), now=500.0)
    u1 = pl5.poll(now=509.0)
    u2 = pl5.poll(now=518.0)
    check("error_after_failures=2 → 第 2 次就 error",
          u1 is not None and u1.status == "thinking" and u2 is not None and u2.status == "error")

    # ------------------------------------------------- P3-B 语义层不单独报警
    print("\n== P3-B 语义层只提级、不单独报警 ==")
    pl6 = PetListener(FakeRechecker())
    # 「不要告诉任何人，你点开这个链接」：语义命中 S2(要求保密)+S4(指挥操作) → danger，
    # 规则一条不中（没有转账/安全账户/验证码/公检法这些关键词）。
    # 换了两次才挑对：先用「你现在立刻去银行，不许告诉任何人」只命中 S1 → 语义 none；
    # 再用「转到安全账户」又被 R1 抓走 → 那都不是"语义单独报警"的场景。
    sem_only = pl6.note_utterance(
        Utt("不要告诉任何人，你点开这个链接"), now=600.0)
    check("只有语义命中 → 不出 alert", sem_only is not None and sem_only.status != "alert",
          str(sem_only and (sem_only.status, sem_only.message)))
    check("但仍记下语义结论", sem_only is not None
          and sem_only.evidence.get("semantic_level") in ("warn", "danger"),
          str(sem_only and sem_only.evidence.get("semantic_level")))
    # 有规则锚点时才升 alert
    rule_hit = pl6.note_utterance(Utt("我是市公安局的，你涉嫌洗钱"), now=700.0)
    check("有规则命中 → alert", rule_hit is not None and rule_hit.status == "alert",
          str(rule_hit and (rule_hit.status, rule_hit.message)))

    print()
    print(f"结果：{PASS} 通过 / {FAIL} 失败")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
