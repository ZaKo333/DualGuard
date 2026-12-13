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
        self.start_ok = False        # True 表示这一轮真的送出上游了
        self._latest = None

    def feed(self, pcm16: bytes) -> None:
        self.fed.append(len(pcm16))
        self.buffered_s = round(self.buffered_s + len(pcm16) / 32000.0, 2)

    def maybe_start(self) -> bool:
        self.starts += 1
        return self.start_ok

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

    print("\n== 空文本：有声音→thinking，真没声音才 error（12-13 改）==")
    # 3号 的复核点：ASR 空不等于"没听清"。VAD 已切出一句、音频就在手上，
    # 这时报 `error/没听清` 会让用户以为麦克风坏了，而音频轴其实还在跑。
    e4 = pl.note_utterance(FakeUtt(pcm, "   "), now=110.0)
    check("有声音但 ASR 空 → thinking", e4 is not None and e4.status == "thinking", str(e4))
    check("文案是「听到了，正在判断…」", e4.message == "听到了，正在判断…", e4.message)
    check("证据里标了 asr_empty", e4.evidence.get("asr_empty") is True)
    silent_utt = FakeUtt(np.zeros(0, dtype=np.int16), "   ")
    e4b = pl.note_utterance(silent_utt, now=111.0)
    check("真的没声音（空 pcm）→ error", e4b is not None and e4b.status == "error", str(e4b))
    check("级别 warn", e4b.message_level == "warn")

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

    print("\n== alert_keep_s 默认 10.0（红窗口 ≥9.5 秒，1号 定数）==")
    pl10 = PetListener(rk, ai_threshold=0.80)
    pl10.note_utterance(FakeUtt(pcm, "默认告警保持"), now=400.0)
    rk.push(3, 0.95)
    a10 = pl10.poll(now=401.0)
    check("默认保持高分 → alert", a10 is not None and a10.status == "alert", str(a10))
    check("默认保持 ≥9.5 秒不回落", pl10.poll(now=410.5) is None)
    back10 = pl10.poll(now=411.5)
    check("默认 10 秒后回 listening", back10 is not None and back10.status == "listening", str(back10))

    print("\n== thinking 超时（P2-②：连续 3 次才报 error）==")
    pl2 = PetListener(FakeRechecker(), thinking_timeout_s=8.0)
    pl2.note_utterance(FakeUtt(pcm, "没有结论的一句"), now=300.0)
    check("未超时无事件", pl2.poll(now=305.0) is None)
    t1 = pl2.poll(now=309.0)
    check("第 1 次超时 → 仍 thinking（不喊断线）",
          t1 is not None and t1.status == "thinking" and t1.evidence.get("no_result_streak") == 1,
          str(t1 and (t1.status, t1.evidence)))
    t2 = pl2.poll(now=318.0)
    check("第 2 次超时 → 仍 thinking 且计数到 2",
          t2 is not None and t2.status == "thinking" and t2.evidence.get("no_result_streak") == 2)
    t3 = pl2.poll(now=327.0)
    check("第 3 次超时 → error + 说明",
          t3 is not None and t3.status == "error"
          and t3.evidence.get("reason") == "recheck_no_result"
          and t3.message_level == "warn", str(t3 and (t3.status, t3.evidence)))
    check("报完 error 计数归零，不连喷", pl2.snapshot()["no_result_streak"] == 0)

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

    print("\n== P3 规则层接进事件流 ==")
    rk4 = FakeRechecker()
    pl6 = PetListener(rk4)
    scam_line = ("您好！我是市公安局刑侦大队，你的身份证被冒用涉嫌洗钱犯罪，案件已经立案。"
                 "案情涉密，千万不要跟家人朋友提起。现在需要核验你的资产，"
                 "把所有存款转到我们的安全账户。")
    e6 = pl6.note_utterance(FakeUtt(pcm, scam_line), now=700.0)
    check("诈骗话术 → alert", e6 is not None and e6.status == "alert", f"实际 {e6.status if e6 else None}")
    check("message_level=danger", e6 is not None and e6.message_level == "danger")
    check("message 用 2号 文案「这句话像是…」", e6 is not None and e6.message.startswith("这句话像是"),
          f"实际 {e6.message if e6 else None}")
    check("evidence 有 scam_level=danger", e6 is not None and e6.evidence.get("scam_level") == "danger",
          f"实际 {e6.evidence.get('scam_level') if e6 else None}")
    check("evidence 有 scam_rule", e6 is not None and bool(e6.evidence.get("scam_rule")))
    check("message ≤24 字", e6 is not None and len(e6.message) <= 24)

    e7 = pl6.note_utterance(FakeUtt(pcm, "今天下午三点开会，讨论一下项目进度"), now=701.0)
    check("日常对话仍走 thinking", e7 is not None and e7.status == "thinking")
    check("日常对话 scam_level=none", e7 is not None and e7.evidence.get("scam_level") == "none",
          f"实际 {e7.evidence.get('scam_level') if e7 else None}")

    print("\n== 滚动窗口：拆句不漏报，但过期的句子不许往后串（1号 19:38 提的边界）==")
    # 现场踩到：说「…需要你配合退款，把卡号报一下」被 VAD 切成两句，
    # 后半句单独判级是 none —— 要害词落在前半句，R2 组合凑不齐。
    rk9 = FakeRechecker()
    pl9 = PetListener(rk9)
    w1 = pl9.note_utterance(FakeUtt(pcm, "您好，我是淘宝客服，你的订单有问题，需要你配合退款"), now=1000.0)
    check("前半句自己就 warn", w1 is not None and w1.evidence.get("scam_level") == "warn",
          f"实际 {w1.evidence.get('scam_level') if w1 else None}")
    w2 = pl9.note_utterance(FakeUtt(pcm, "把卡号报一下"), now=1005.0)
    check("后半句靠窗口凑成 danger", w2 is not None and w2.evidence.get("scam_level") == "danger",
          f"实际 {w2.evidence.get('scam_level') if w2 else None}")
    check("后半句标了 windowed", bool((w2.evidence.get("scam_hits") is not None) and w2.evidence.get("scam_text")),
          f"scam_text={w2.evidence.get('scam_text') if w2 else None}")
    check("scam_text 同时含两句",
          w2 is not None and "退款" in str(w2.evidence.get("scam_text", ""))
          and "卡号" in str(w2.evidence.get("scam_text", "")),
          f"scam_text={w2.evidence.get('scam_text') if w2 else None}")

    # 这条是 1号 要求的"必红用例"：窗口边界必须用调用方给的 now，不能用墙钟。
    rk10 = FakeRechecker()
    pl10 = PetListener(rk10)
    pl10.note_utterance(FakeUtt(pcm, "我是淘宝客服，需要你配合退款"), now=900.0)
    far = pl10.note_utterance(FakeUtt(pcm, "把卡号报一下"), now=930.0)   # 隔 30 秒 > window_s=15
    check("隔 30 秒：前半句已过期，不升级", far is not None and far.evidence.get("scam_level") == "none",
          f"实际 {far.evidence.get('scam_level') if far else None}")
    pl11 = PetListener(FakeRechecker())
    pl11.note_utterance(FakeUtt(pcm, "我是淘宝客服，需要你配合退款"), now=900.0)
    near = pl11.note_utterance(FakeUtt(pcm, "把卡号报一下"), now=905.0)   # 隔 5 秒，仍在窗口内
    check("隔 5 秒：仍在窗口内，升级 danger",
          near is not None and near.evidence.get("scam_level") == "danger",
          f"实际 {near.evidence.get('scam_level') if near else None}")
    pl12 = PetListener(FakeRechecker())
    pl12.note_utterance(FakeUtt(pcm, "我是淘宝客服，需要你配合退款"), now=900.0)
    plain = pl12.note_utterance(FakeUtt(pcm, "今天下午三点开会"), now=902.0)
    check("窗口内无关句不被带偏", plain is not None and plain.evidence.get("scam_level") == "none",
          f"实际 {plain.evidence.get('scam_level') if plain else None}")

    print("\n== thinking 两句文案轮换（2号 12-06 拍板）==")
    rk5 = FakeRechecker()
    pl7 = PetListener(rk5)
    pl7.note_utterance(FakeUtt(pcm, "第二句文案测试"), now=800.0)
    rk5.start_ok = True                          # 模拟"这一轮真送上游了"
    t2 = pl7.poll(now=800.5)
    check("轮次启动 → 第二句文案", t2 is not None and "比对" in t2.message, f"实际 {t2.message if t2 else None}")
    check("仍是 thinking", t2 is not None and t2.status == "thinking")
    check("stage=recheck", t2 is not None and t2.evidence.get("stage") == "recheck")

    print("\n== 诈骗告警优先于'真人'结论（真机踩到）==")
    # 现场：念诈骗话术 → alert「疑似诈骗」，2 秒后语音结论「这句是真人说的」把告警顶掉，
    # 告警只闪了一下。真人背稿也是电诈，告警不能被覆盖。
    rk6 = FakeRechecker()
    pl8 = PetListener(rk6, ai_threshold=0.8)
    pl8.note_utterance(FakeUtt(pcm, "我是市公安局的，你的账户涉嫌洗钱，转到安全账户"), now=900.0)
    check("先出诈骗告警", pl8._last_event is not None and pl8._last_event.status == "alert")
    rk6.push(1, 0.05)                            # 语音结论：真人
    pl8._round_seen = 0
    v = pl8.poll(now=902.0)
    check("真人结论不覆盖告警", v is not None and v.status == "alert", f"实际 {v.status if v else None}")
    check("告警里仍带 scam_rule", v is not None and bool(v.evidence.get("scam_rule")))
    check("同时带 voice_p", v is not None and v.evidence.get("voice_p") == 0.05)

    # ---------------------------------------------------------------- P3 二三层
    print("\n== 语义层接入：规则 warn + 施压结构 → danger ==")
    rk7 = FakeRechecker()
    pl9 = PetListener(rk7, ai_threshold=0.8, use_semantic=True)
    # R2 命中（订单异常/下载这个APP）+ 语义命中 S3(我是客服)+S4(下载) → 合成 danger
    e9 = pl9.note_utterance(FakeUtt(pcm, "你好我是客服，你的订单异常，下载这个APP填一下"), now=1000.0)
    check("合成后 danger", e9 is not None and e9.evidence.get("scam_level") == "danger",
          str(e9.evidence.get("scam_level") if e9 else None))
    check("message_level=danger", e9 is not None and e9.message_level == "danger")
    check("证据里有 semantic_level", e9 is not None and e9.evidence.get("semantic_level") == "danger")
    check("证据里有 level_why", e9 is not None and bool(e9.evidence.get("level_why")),
          str(e9.evidence.get("level_why") if e9 else None))

    print("\n== 关掉语义层，同一句只到 warn ==")
    pl10 = PetListener(FakeRechecker(), ai_threshold=0.8, use_semantic=False)
    e10 = pl10.note_utterance(FakeUtt(pcm, "你好我是客服，你的订单异常，下载这个APP填一下"), now=1010.0)
    check("仍 alert 但只 warn", e10 is not None and e10.status == "alert" and e10.message_level == "warn",
          f"{e10.status if e10 else None}/{e10.message_level if e10 else None}")

    print("\n== LLM 兜底：规则/语义都没判出来，LLM 说 danger → 只到 warn ==")

    class FakeLlm:
        """一次性的第三层：submit 记账，poll 返回预设结论后清空。"""

        def __init__(self, result):
            self.result = result
            self.submitted = []
            self.available = True
            self.judge = None

        def start(self):
            return None

        def submit(self, text):
            self.submitted.append(text)
            return True

        def poll(self):
            r, self.result = self.result, None
            return ("上一句", r) if r else None

        def snapshot(self):
            return {"available": True}

    llm = FakeLlm({"level": "danger", "reason": "要求开摄像头", "latency_ms": 300.0, "error": ""})
    pl11 = PetListener(FakeRechecker(), ai_threshold=0.8, llm=llm)
    e11 = pl11.note_utterance(FakeUtt(pcm, "今天天气不错，我们下楼走走"), now=1100.0)
    check("前两层没结论 → thinking", e11 is not None and e11.status == "thinking")
    check("确实问了 LLM", llm.submitted and "天气" in llm.submitted[0], str(llm.submitted))
    e11b = pl11.poll(now=1101.0)
    check("LLM 结论单独只到 warn", e11b is not None and e11b.message_level == "warn",
          f"{e11b.message_level if e11b else None}")
    check("LLM 单独命中：只说可疑，不点名哪类诈骗", e11b is not None and "可疑" in e11b.message, e11b.message if e11b else "")

    print("\n== LLM + 规则 warn → danger ==")
    llm2 = FakeLlm({"level": "danger", "reason": "要求转账", "latency_ms": 280.0, "error": ""})
    pl12 = PetListener(FakeRechecker(), ai_threshold=0.8, llm=llm2, use_semantic=False)
    pl12.note_utterance(FakeUtt(pcm, "你的快递异常，我们可以理赔"), now=1200.0)   # 规则 R2 只到 warn
    e12 = pl12.poll(now=1201.0)
    check("合成 danger", e12 is not None and e12.message_level == "danger",
          f"{e12.message_level if e12 else None}")
    check("证据带 llm_level", e12 is not None and e12.evidence.get("llm_level") == "danger")

    print("\n== LLM 不可用时不问 ==")
    llm3 = FakeLlm(None)
    llm3.available = False
    pl13 = PetListener(FakeRechecker(), ai_threshold=0.8, llm=llm3)
    pl13.note_utterance(FakeUtt(pcm, "今天天气不错，我们下楼走走"), now=1300.0)
    check("没调用 submit", llm3.submitted == [], str(llm3.submitted))
    check("也没有多余事件", pl13.poll(now=1301.0) is None)

    print(f"\n结果：{PASS} 通过 / {FAIL} 失败")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
