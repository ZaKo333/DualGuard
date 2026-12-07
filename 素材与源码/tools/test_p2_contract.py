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
    print("== 2026-12-07 23:05 修订：去重窗口只覆盖最近 2 句 ==")
    # 2号 Q3-①：不做同人判定，改用"最近 2 句 + 间隔 <dedup_s"。这样两个人先后说同一句
    # （中间隔了别的句子、或超过 3 秒）不会被吞。
    # 注意 deque 的 maxlen=2 存的是**前两句**：A,B,A 时窗口里是 [A,B] → 算重复；
    # A,B,C,A 时窗口里是 [B,C] → A 已被挤出 → 放行。第一版我把这两条写反了。
    pl7 = PetListener(FakeRechecker(), dedup_s=3.0)
    pl7.note_utterance(Utt("我是市公安局的"), now=800.0)
    pl7.note_utterance(Utt("你涉嫌洗钱"), now=800.5)
    back = pl7.note_utterance(Utt("我是市公安局的"), now=801.0)
    check("A,B,A → 仍算重复（A 还在前 2 句里）", back is None, str(back and back.message))

    pl8 = PetListener(FakeRechecker(), dedup_s=3.0)
    pl8.note_utterance(Utt("我是市公安局的"), now=900.0)
    pl8.note_utterance(Utt("嗯"), now=900.2)
    pl8.note_utterance(Utt("好的"), now=900.4)
    later = pl8.note_utterance(Utt("我是市公安局的"), now=900.6)
    check("A,B,C,A → 放行（A 被挤出前 2 句）", later is not None, str(later and later.message))
    # 时间窗仍然独立生效：隔了 2 句但超过 dedup_s 也要放行
    pl8b = PetListener(FakeRechecker(), dedup_s=3.0)
    pl8b.note_utterance(Utt("我是市公安局的"), now=950.0)
    pl8b.note_utterance(Utt("嗯"), now=955.0)
    late2 = pl8b.note_utterance(Utt("我是市公安局的"), now=956.0)
    check("同一句但隔了 6 秒 → 放行（时间窗优先）", late2 is not None,
          str(late2 and late2.message))

    print("\n== 2026-12-07 23:05 修订：5xx 与 timeout 分开计数 ==")

    class NoteRechecker(FakeRechecker):
        """给 latest() 塞一条"无分数 + note"，用来测失败分类。"""

        def __init__(self, note: str) -> None:
            super().__init__()
            self.note = note
            self.rid = 0

        def push(self) -> None:
            self.rid += 1
            self._latest = {"round_id": self.rid, "p_fake": None, "note": self.note}

    # 5xx 连续 3 次 → error（reason=recheck_5xx）
    rk5 = NoteRechecker("复核服务 HTTP 502: bad gateway")
    pl9 = PetListener(rk5, thinking_timeout_s=99.0, error_after_5xx=3, error_after_timeout=5)
    pl9.note_utterance(Utt("测试一句"), now=1000.0)
    ev1 = ev2 = ev3 = None
    for i in range(3):
        rk5.push()
        got = pl9.poll(now=1000.5 + i * 0.1)
        if i == 0:
            ev1 = got
        elif i == 1:
            ev2 = got
        else:
            ev3 = got
    check("第 1 次 5xx 不出 error", ev1 is None or ev1.status != "error",
          str(ev1 and ev1.status))
    check("第 2 次 5xx 不出 error", ev2 is None or ev2.status != "error",
          str(ev2 and ev2.status))
    check("第 3 次 5xx → error", ev3 is not None and ev3.status == "error",
          str(ev3 and ev3.status))
    check("原因写 recheck_5xx", ev3 is not None and ev3.evidence.get("reason") == "recheck_5xx",
          str(ev3 and ev3.evidence.get("reason")))

    # timeout 连续 5 次才报（前 4 次不该报）
    rkt = NoteRechecker("复核异常：TimeoutError('timed out')")
    pl10 = PetListener(rkt, thinking_timeout_s=99.0, error_after_5xx=3, error_after_timeout=5)
    pl10.note_utterance(Utt("测试一句"), now=1100.0)
    seq = []          # 每轮状态（None 表示这一轮没出事件）
    for i in range(5):
        rkt.push()
        got = pl10.poll(now=1100.5 + i * 0.1)
        seq.append(got.status if got is not None else None)
    check("timeout 前 4 次都不报 error", all(s != "error" for s in seq[:4]), str(seq))
    check("timeout 第 5 次 → error(recheck_timeout)", seq[4] == "error", str(seq))
    # 上面只证明了"第 5 次报"，还要证明它带的是 timeout 那条线
    rkt2 = NoteRechecker("复核异常：TimeoutError()")
    pl10b = PetListener(rkt2, thinking_timeout_s=99.0, error_after_5xx=3, error_after_timeout=5)
    pl10b.note_utterance(Utt("测试一句"), now=1150.0)
    last = None
    for i in range(5):
        rkt2.push()
        got = pl10b.poll(now=1150.5 + i * 0.1)
        if got is not None and got.status == "error":
            last = got
            break
    check("error 的 reason 是 recheck_timeout",
          last is not None and last.evidence.get("reason") == "recheck_timeout",
          str(last and last.evidence.get("reason")))

    # 两路不混算：5xx×2 然后 timeout×2 不该触发任何一条线
    rkm = NoteRechecker("复核服务 HTTP 500: oops")
    pl11 = PetListener(rkm, thinking_timeout_s=99.0, error_after_5xx=3, error_after_timeout=5)
    pl11.note_utterance(Utt("测试一句"), now=1200.0)
    mixed = []
    for i, note in enumerate(["复核服务 HTTP 500: oops", "复核服务 HTTP 503: x",
                              "复核异常：TimeoutError()", "复核异常：TimeoutError()"]):
        rkm.note = note
        rkm.push()
        got = pl11.poll(now=1200.5 + i * 0.1)
        mixed.append(got.status if got is not None else None)
    check("5xx×2 + timeout×2 → 一条都没到阈值（不混算）",
          all(s != "error" for s in mixed), str(mixed))
    snap = pl11.snapshot()
    check("两条计数各自记录", snap["streak_5xx"] == 0 and snap["streak_timeout"] == 2,
          f"5xx={snap['streak_5xx']} timeout={snap['streak_timeout']}")

    print("\n== R1 的 60 秒累积兜底（2026-12-07 23:05 后半） ==")
    # 真实话术是分句推进的：单看每句都不够三个要素，组合门永远开不了。
    pl12 = PetListener(FakeRechecker(), accumulate_window_s=60.0)

    s1 = pl12.note_utterance(Utt("我是市公安局的"), now=1300.0)
    check("只有身份要素 → warn（不是 danger）",
          s1 is not None and s1.evidence.get("scam_level") == "warn",
          str(s1 and s1.evidence.get("scam_level")))
    check("留了 R1 锚点", pl12._anchor_rule == "R1", pl12._anchor_rule)

    s2 = pl12.note_utterance(Utt("你涉嫌洗钱"), now=1312.0)
    check("12 秒后补上案件要素 → 升 danger",
          s2 is not None and s2.evidence.get("scam_level") == "danger",
          str(s2 and s2.evidence.get("scam_level")))
    acc = (s2.evidence.get("accumulated") if s2 else None) or {}
    # second 记的是"第二个信号是什么"。这里两句都是 R1，靠的是**要素推进**
    # （身份先到、案件后到），所以 second 形如 "R1:case_claim"。
    check("留痕：锚点规则/间隔/第二个信号",
          acc.get("anchor_rule") == "R1"
          and str(acc.get("second") or "").startswith("R1:")
          and isinstance(acc.get("anchor_age_s"), float),
          str(acc))

    # 真正合格的"第二个信号"：另一条规则
    pl13 = PetListener(FakeRechecker(), accumulate_window_s=60.0)
    pl13.note_utterance(Utt("我是市公安局的"), now=1400.0)
    s3 = pl13.note_utterance(Utt("您的快递异常，我们帮您理赔"), now=1420.0)
    check("R1 锚点 + R2 客服 → danger",
          s3 is not None and s3.evidence.get("scam_level") == "danger",
          str(s3 and s3.evidence.get("scam_level")))
    acc3 = (s3.evidence.get("accumulated") if s3 else None) or {}
    check("second 记的是 R2", acc3.get("second") == "R2", str(acc3))

    # 语义层也能当第二个信号（有规则锚点时才允许，仍符合 P3-B"语义不单独报警"）
    pl14 = PetListener(FakeRechecker(), accumulate_window_s=60.0)
    pl14.note_utterance(Utt("我是市公安局的"), now=1500.0)
    s4 = pl14.note_utterance(Utt("不要告诉任何人，你点开这个链接"), now=1510.0)
    check("R1 锚点 + 语义施压 → danger",
          s4 is not None and s4.evidence.get("scam_level") == "danger",
          str(s4 and s4.evidence.get("scam_level")))
    check("second 记的是语义", str(((s4.evidence.get("accumulated") or {}).get("second"))
                              ).startswith("semantic:"),
          str((s4.evidence.get("accumulated") or {}).get("second")))

    # 超出 60 秒 → 不升
    pl15 = PetListener(FakeRechecker(), accumulate_window_s=60.0)
    pl15.note_utterance(Utt("我是市公安局的"), now=1600.0)
    s5 = pl15.note_utterance(Utt("您的快递异常，我们帮您理赔"), now=1662.0)
    check("隔了 62 秒 → 不升（仍是 warn）",
          s5 is not None and s5.evidence.get("scam_level") == "warn",
          str(s5 and s5.evidence.get("scam_level")))

    # 同一条 R1 反复说、没有别的信号 → 不升
    pl16 = PetListener(FakeRechecker(), accumulate_window_s=60.0)
    pl16.note_utterance(Utt("我是市公安局的"), now=1700.0)
    s6 = pl16.note_utterance(Utt("我是市公安局的，你是哪位"), now=1705.0)
    check("同一锚点重复（还只有身份）→ 不升",
          s6 is not None and s6.evidence.get("scam_level") == "warn",
          str(s6 and s6.evidence.get("scam_level")))

    # 锚点不该被无限续命：同一规则重复命中不刷新时间戳
    pl17 = PetListener(FakeRechecker(), accumulate_window_s=10.0)
    pl17.note_utterance(Utt("我是市公安局的"), now=1800.0)
    pl17.note_utterance(Utt("我是市公安局的"), now=1806.0)
    check("重复命中不刷新锚点时间", pl17._anchor_ts == 1800.0, str(pl17._anchor_ts))
    s7 = pl17.note_utterance(Utt("您的快递异常，我们帮您理赔"), now=1812.0)
    check("窗口从第一次说起算（12s > 10s）→ 不升",
          s7 is not None and s7.evidence.get("scam_level") == "warn",
          str(s7 and s7.evidence.get("scam_level")))

    print()
    print(f"结果：{PASS} 通过 / {FAIL} 失败")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
