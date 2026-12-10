"""P3 规则层测试（2号 2026-12-06 契约：数据文件 + R1~R7 + none/warn/danger）。

跑法：python tools/test_scam_rules.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from server.core import scam_rules as sr  # noqa: E402

PASS = FAIL = 0


def check(name: str, cond: bool, extra: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [ok] {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name}" + (f"  {extra}" if extra else ""))


def main() -> int:
    print("== 规则库加载（必须是数据文件，不是硬编码）==")
    rules = sr.load_rules(force=True)
    check("规则库非空", len(rules) >= 6, f"实际 {len(rules)}")
    check("有 R1 公检法", any(r.rule_id == "R1" for r in rules))
    check("有 R2 客服", any(r.rule_id == "R2" for r in rules))
    check("每条规则都有名字", all(r.name for r in rules))
    check("规则库文件存在", sr.RULES_PATH.exists(), str(sr.RULES_PATH))

    print("\n== 四段演示话术（主人的真实脚本）==")
    scripts = [
        ("你好，我是市公安局刑侦大队，你的身份证被冒用涉嫌洗钱犯罪，案件已经立案，"
         "现在需要核验你的资产，把所有存款转到我们的安全账户，核验完成立刻原路退回", "R1"),
        ("您好，我是某某电商客服，您的订单异常，快递丢失了可以双倍赔付，"
         "麻烦您下载这个APP，开一下屏幕共享，把验证码报给我", "R2"),
        ("在家就能做，刷单返利，一天三百，先垫付一下马上返你，做任务就有佣金", "R7"),
        ("小王，我在开会不方便接电话，有个急事你先垫付一下，转账给我，今天之内", "R3"),
    ]
    for text, want in scripts:
        r = sr.analyze(text)
        check(f"{want} 段判 danger", r["scam_level"] == "danger", f"实际 {r['scam_level']}")
        check(f"{want} 段命中 {want}", want in r["scam_rules"], f"实际 {r['scam_rules']}")

    print("\n== 六类单条命中 → warn（不到 danger）==")
    singles = [
        # R1 已改成强信号（2号 2026-12-07 23:05 Q1）：单条规则要升 danger 得"要素≥2"。
        # 这里刻意用**只有一个要素**的句子（只有 case_claim，没有自称身份、也没要求动钱）。
        ("你涉嫌洗钱，请配合调查", "R1"),
        ("您的快递异常，可以理赔", "R2"),
        ("这是我的新号，有急事找你", "R3"),
        ("老师带单，收益翻倍，稳赚", "R4"),
        ("你电脑中毒了，装个向日葵我帮你看一下", "R5"),
        ("我家里出事了，先借我点路费", "R6"),
        ("做任务有佣金，一天三百", "R7"),
    ]
    for text, want in singles:
        r = sr.analyze(text)
        check(f"{want} 单条 → warn", r["scam_level"] == "warn", f"实际 {r['scam_level']}")
        check(f"{want} 命中", want in r["scam_rules"], f"实际 {r['scam_rules']}")

    print("\n== 强信号组合门（R1 要素≥2 才升 danger）==")
    # 2号 2026-12-07 23:05 Q1 的正反两个样本，必须同时成立才算修对。
    r = sr.analyze("我是市公安局的，你的身份证被冒用涉嫌洗钱")
    check("自称身份+声称涉案 → danger", r["scam_level"] == "danger", f"实际 {r['scam_level']}")
    check("strong_rule 记到 R1", r.get("strong_rule") == "R1", str(r.get("strong_rule")))
    r = sr.analyze("我没涉嫌任何事")
    check("只有词、没要素组合 → 不到 danger", r["scam_level"] in {"none", "warn"},
          f"实际 {r['scam_level']}")
    r = sr.analyze("我是派出所的，你涉嫌洗钱")
    check("身份+涉案（两个要素）→ danger", r["scam_level"] == "danger", f"实际 {r['scam_level']}")

    print("\n== 高危组合：两个词同现 → danger ==")
    combos = [
        "把钱转到安全账户上去",
        "开个屏幕共享，我看看你的银行页面",
        "刷单要先垫付本金",
        "你装向日葵，然后告诉我银行卡密码",
    ]
    for text in combos:
        r = sr.analyze(text)
        check(f"组合「{text[:12]}」→ danger", r["scam_level"] == "danger", f"实际 {r['scam_level']}")

    print("\n== 两条不同规则同时命中 → danger ==")
    r = sr.analyze("我是公安的，你快递丢了要双倍赔付")
    check("两规则 → danger", r["scam_level"] == "danger", f"实际 {r['scam_level']}")
    check("两规则都记下", len(r["scam_rules"]) >= 2, f"实际 {r['scam_rules']}")

    print("\n== 日常对话必须 ≤ none（误报是这层的主要成本）==")
    dailies = [
        "我明天给你转账还你那两百块",
        "银行的验证码发到我手机上",
        "我老板让我加班到九点",
        "这个月房租要交了，先垫一下",
        "你好",
        "在吗",
        "方便吗",
        "谢谢啊",
        "好的，我明天再看",
        "我今天下午去开会，晚点回你",
    ]
    for text in dailies:
        r = sr.analyze(text)
        check(f"「{text}」不告警", r["scam_level"] == "none", f"实际 {r['scam_level']} {r['scam_rules']}")

    print("\n== 边界 ==")
    for text in ["", "   ", "。。。", None, "？！"]:
        r = sr.analyze(text or "")
        check(f"边界 {text!r} → none", r["scam_level"] == "none")
    check("analyze 返回字段齐全",
          all(k in sr.analyze("你好") for k in ("scam_level", "scam_rule", "scam_name", "scam_hits", "reasons")))
    check("dumps 是 JSON", sr.dumps("你好").startswith("{"))
    check("level_of 映射 danger=3", sr.level_of(sr.match("安全账户转账")) == 3)
    check("level_of 映射 none=0", sr.level_of(sr.match("你好")) == 0)

    # 2号 2026-12-09 19:05：判级器不该调私有接口 —— `norm`/`rule_by_id`/`rule_words`/`rule_in_text`
    # 是这次补的公开面，`_norm` 退成别名（老调用点不用改）。
    print("\n== 公开接口（判级器用的那四个） ==")
    check("norm 公开且与 _norm 一致", sr.norm("安全 账户！") == sr._norm("安全 账户！"),
          f"{sr.norm('安全 账户！')!r}")
    check("norm 去句读", sr.norm("把卡号，报一下。") == "把卡号报一下")
    r2 = sr.rule_by_id("R2")
    check("rule_by_id 取到 R2", r2 is not None and r2.rule_id == "R2")
    check("rule_by_id 取不到 → None", sr.rule_by_id("R99") is None)
    check("rule_by_id 空串 → None", sr.rule_by_id("") is None)
    words = sr.rule_words(r2)
    check("rule_words 非空且都是非空串", bool(words) and all(isinstance(w, str) and w for w in words),
          f"{len(words)} 个")
    check("rule_words 去重", len(words) == len(set(words)), f"{len(words)} vs {len(set(words))}")
    check("rule_words(None) → []", sr.rule_words(None) == [])
    # 判"这一句有没有参与那条结论"：片段句只含要素（卡号），不含关键词（退款）
    check("rule_in_text：片段句里有要素 → True", sr.rule_in_text("R2", "把卡号报一下") is True)
    check("rule_in_text：完全无关 → False", sr.rule_in_text("R2", "今天下午三点开会") is False)
    check("rule_in_text：空文本 → False", sr.rule_in_text("R2", "") is False)
    check("rule_in_text：规则不存在 → False", sr.rule_in_text("R99", "把卡号报一下") is False)


    print(f"\n结果：{PASS} 通过 / {FAIL} 失败")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
