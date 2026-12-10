"""语义层（P3 第二层）的确定性测试：不需要网络、不需要麦克风。

覆盖四件事：
1. 四段真实诈骗话术必须命中"施压结构"（这是它存在的理由）；
2. 日常对话不能报（误报比漏报贵）；
3. 判级规则：>=3 组 danger / ==2 组 warn / <=1 组 none；
4. 三层合成本身（`combine()`）的各种组合——这是唯一出口，必须单独测。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.core import scam_semantic as S  # noqa: E402

FAILED: list[str] = []
COUNT = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global COUNT
    COUNT += 1
    if cond:
        print(f"  [ok] {name}")
    else:
        print(f"  [FAIL] {name}  {detail}")
        FAILED.append(name)


def lvl(text: str) -> str:
    return str(S.analyze(text)["semantic_level"])


def main() -> int:
    print("== 1. 真实诈骗话术必须命中施压结构 ==")
    cases = {
        "公检法": "我是市公安局刑侦大队的，你的身份证被冒用涉嫌洗钱，现在就配合调查，不要告诉任何人，"
                 "把资金转到安全账户接受审查",
        "客服退款": "你好我是客服，你的快递丢失了我们双倍赔付，马上就过期了，下载这个APP填一下银行卡信息",
        "刷单返利": "这个是做任务返利的，你先垫付三百，半小时内做完今天之内就返你本金加佣金",
        "冒充老板": "我现在在开会不方便接电话，你马上转一笔钱到我给的账户，别告诉别人",
    }
    for name, text in cases.items():
        r = S.analyze(text)
        check(f"{name} 判 danger", r["semantic_level"] == "danger", str(r["semantic_groups"]))
        check(f"{name} 有组合证据", bool(r["semantic_combo"]), str(r["semantic_combo"]))
        check(f"{name} 有理由", bool(r["semantic_reasons"]), str(r["semantic_reasons"]))

    print("== 2. 日常对话不能误报 ==")
    normal = [
        "我明天给你转账还你那两百块，别急",
        "我现在就要出门了，回头再聊",
        "这个月房租我马上转给你",
        "老板让我加班到九点，我先不吃了",
        "你好，请问这个快递到哪了",
        "谢谢啊，改天请你吃饭",
        "我在法院工作，今天开庭挺累的",
        "验证码我收到了，等下填一下",
        "这个APP下载了挺好用的",
        "孩子发烧了，我马上去医院",
    ]
    for text in normal:
        got = lvl(text)
        check(f"日常不报：{text[:14]}…", got == "none", f"得到 {got}")

    print("== 3. 判级边界：组数决定档位 ==")
    one = S.match("我马上就到")
    check("单组 → none", S.level_name(one, []) == "none", str([h.group_id for h in one]))
    two = S.match("我现在就转给你，别告诉别人")
    check("两组 → warn", S.level_name(two, []) == "warn", str([h.group_id for h in two]))
    three = S.match("我现在就转给你，别告诉别人，不然冻结你的账户")
    check("三组 → danger", S.level_name(three, []) == "danger", str([h.group_id for h in three]))

    print("== 4. 结构性组合单独成立 ==")
    combo = S.match("半小时内把钱转过去，不然就冻结")
    check("时限+后果 → danger", S.level_name(combo, [("S1", "S5")]) == "danger",
          str([h.group_id for h in combo]))
    check("同一组不给组合", S.level_name(S.match("马上马上马上"), [("S1", "S5")]) == "none")

    print("== 5. 输入边界 ==")
    check("空串 none", lvl("") == "none")
    check("纯标点 none", lvl("。。。！！") == "none")
    check("太短不判（<4 字）", lvl("快转") == "none")
    check("None 不炸", S.analyze("")["semantic_level"] == "none")
    check("重复词不叠加成 danger", lvl("赶紧赶紧赶紧赶紧") == "none")

    print("== 6. combine() 三层合成（唯一出口）==")
    c = S.combine
    check("rule danger → danger", c("danger", "none", "none")[0] == "danger")
    check("rule warn + sem warn → danger", c("warn", "warn", "none")[0] == "danger")
    check("rule warn + sem none → warn", c("warn", "none", "none")[0] == "warn")
    check("rule none + sem danger → 只到 warn", c("none", "danger", "none")[0] == "warn")
    check("rule none + sem warn → warn", c("none", "warn", "none")[0] == "warn")
    check("全 none → none", c("none", "none", "none")[0] == "none")
    check("llm danger 单独 → 只到 warn", c("none", "none", "danger")[0] == "warn")
    check("llm danger + rule warn → danger", c("warn", "none", "danger")[0] == "danger")
    check("llm danger + sem warn → danger", c("none", "warn", "danger")[0] == "danger")
    check("llm warn → warn", c("none", "none", "warn")[0] == "warn")
    check("垃圾输入按 none 处理", c("???", "", None)[0] == "none")  # type: ignore[arg-type]
    check("依据可读", "semantic" in " ".join(c("warn", "warn", "none")[1]))

    print("== 7. 热加载（改 yaml 不用重启）==")
    groups, combos = S.load_library()
    check("读到 8 组", len(groups) == 8, str(len(groups)))
    check("读到 5 个组合", len(combos) == 5, str(len(combos)))
    check("强制重载一致", len(S.load_library(force=True)[0]) == len(groups))

    print()
    if FAILED:
        print(f"结果：{COUNT - len(FAILED)} 通过 / {len(FAILED)} 失败")
        for f in FAILED:
            print("  失败：", f)
        return 1
    print(f"结果：{COUNT} 通过 / 0 失败")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
