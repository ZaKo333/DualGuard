"""`server/core/scam_rules.py` 的自测。

正样本直接用 `鉴真基线测试/话术-四段.txt` 的四段真实话术（人工念稿，不是网上抄的），
外加反诈宣传里最常见的三种"硬动作"。负样本是日常对话——**必须一个都别报**，
因为桌宠挂在常开麦克风上，误报的代价是用户把它关掉。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from server.core import scam_rules as sr        # noqa: E402

PASS = FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [ok] {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name}  {detail}")


SCRIPT = Path(__file__).resolve().parents[2] / "鉴真基线测试" / "话术-四段.txt"


def main() -> int:
    print("\n== 四段真实话术必须 3 级 ==")
    lines = [ln.strip() for ln in SCRIPT.read_text(encoding="utf-8").splitlines() if ln.strip()]
    check("读到四段", len(lines) == 4, f"实际 {len(lines)} 段")
    names = ["冒充公检法", "客服退款", "刷单返利", "冒充老板"]
    for i, (line, want) in enumerate(zip(lines, names)):
        r = sr.analyze(line)
        check(f"第{i+1}段 → 3 级", r["scam_level"] == 3, f"实际 {r['scam_level']} {r['scam_rule']}")
        check(f"第{i+1}段 命中含「{want}」", any(h["category"] == want or h["name"] == want for h in r["hits"]),
              f"命中 {[h['name'] for h in r['hits']]}")

    print("\n== 三个硬动作：单独出现就 3 级 ==")
    for text, tag in (
        ("你把屏幕共享打开，我帮你操作", "屏幕共享"),
        ("把你收到的验证码念给我", "验证码"),
        ("钱先转到我们的安全账户", "安全账户"),
    ):
        r = sr.analyze(text)
        check(f"{tag} → 3 级", r["scam_level"] == 3, f"实际 {r['scam_level']}")

    print("\n== 日常对话：一个都不能报（level ≤ 1）==")
    daily = [
        "今天下午三点开会，讨论一下项目进度",
        "我明天给你转账还你那两百块",
        "你吃了吗，晚上一起吃饭吗",
        "这个快递怎么还没到，我查一下订单",
        "孩子这次考试考得不错，老师表扬了",
        "我老板今天让我加班到九点，累死了",
        "这个 App 我下载了，还挺好用的",
        "银行的验证码发到我手机上了，我自己看一下",
    ]
    for text in daily:
        r = sr.analyze(text)
        check(f"不误报：{text[:12]}…", r["scam_level"] <= 1,
              f"实际 {r['scam_level']} {r['scam_rule']}")

    print("\n== 边界与脏输入 ==")
    check("空串", sr.analyze("")["scam_level"] == 0)
    check("纯标点", sr.analyze("。。。！？")["scam_level"] == 0)
    check("None 不崩", sr.analyze(None)["scam_level"] == 0)      # type: ignore[arg-type]
    check("空白夹杂也能命中", sr.analyze("安全 账 户")["scam_level"] == 3)
    r = sr.analyze("我是市公安局的，你的账户涉嫌洗钱")
    check("公检法两条弱信号 → 3 级", r["scam_level"] == 3, f"实际 {r['scam_level']}")
    r = sr.analyze("我们是公安局的")
    check("只有身份一个弱信号 → 1 级", r["scam_level"] == 1, f"实际 {r['scam_level']}")
    check("scam_rule 是短名（≤12 字）", len(sr.analyze(lines[0])["scam_rule"]) <= 12)
    check("to_dict 可序列化", isinstance(sr.dumps(lines[0]), str))

    print(f"\n结果：{PASS} 通过 / {FAIL} 失败")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
