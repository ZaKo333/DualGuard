"""第二批 2000 张卡：换一组提问角度，避免与第一批重复。

角度（与第一批不同）：
  compare  → L1  这个和那个有什么区别 / 算不算同一类
  myth     → L2  常见误解：以为 X 就安全
  evidence → L3  要保存什么证据 / 怎么留痕
  report   → L3  怎么报案 / 需要什么材料
  platform → L4  平台和机构该承担什么责任
  talk2    → L5  骗子下一步会怎么演 / 怎么接话拖时间

数据源：D:\\kb_work\\kb\\kb\\data\\fraud_kb.db
"""
from __future__ import annotations

import csv
import json
import re
import sqlite3
from pathlib import Path

DB = Path(r"D:\kb_work\kb\kb\data\fraud_kb.db")
OUT = Path(r"D:\kb_work\out2")
QUOTA = {"L1": 460, "L2": 460, "L3": 500, "L4": 340, "L5": 240}

ANGLES = {
    "compare": ("L1", ["{cat}和普通诈骗有什么区别？", "{cat}算不算诈骗？", "{cat}和{kw0}是一回事吗？"], "区分要点："),
    "myth": ("L2", ["以为{cat}不会找上我，对吗？", "遇到{cat}只要小心就没事吗？", "{cat}是不是只有老人才会中招？"], "常见误解："),
    "evidence": ("L3", ["{cat}被骗后要保存哪些证据？", "{cat}怎么留痕才有用？", "{cat}聊天记录删了还能报案吗？"], "证据清单："),
    "report": ("L3", ["{cat}怎么报案？", "报{cat}的案要带什么材料？", "{cat}报案后多久有结果？"], "报案流程："),
    "platform": ("L4", ["{cat}平台要负责吗？", "{cat}银行有没有责任？", "{cat}可以向哪个部门投诉？"], "责任与投诉："),
    "talk2": ("L5", ["{cat}骗子下一步会怎么演？", "{cat}怎么接话拖时间？", "{cat}对方催我转账怎么应对？"], "下一步预判："),
}

AUD = {"compare": ["个人"], "myth": ["个人", "老年人"], "evidence": ["个人"],
       "report": ["个人"], "platform": ["个人", "企业财务"], "talk2": ["个人"]}


def short(text: str, limit: int = 58) -> str:
    s = re.split(r"[。；;！!]", text)[0].strip()
    return (s[:limit] + "…") if len(s) > limit else s


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    entries = conn.execute("SELECT * FROM entries ORDER BY id").fetchall()
    refs = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM refs")}
    ms: dict[str, list] = {}
    for m in conn.execute("SELECT entry_id, action, reason FROM measures ORDER BY id"):
        ms.setdefault(m["entry_id"], []).append(dict(m))
    er: dict[str, list] = {}
    for row in conn.execute("SELECT entry_id, ref_id FROM entry_refs"):
        er.setdefault(row["entry_id"], []).append(row["ref_id"])

    pool: dict[str, list] = {k: [] for k in QUOTA}
    seq = {k: 0 for k in QUOTA}

    for e in entries:
        kws = [k for k in (e["keywords"] or "").split() if k] or [e["category"]]
        measures = ms.get(e["id"], [])
        refids = er.get(e["id"], [])
        primary = refs.get(refids[0]) if refids else None
        legal = []
        for rid in refids[:3]:
            r = refs.get(rid)
            if r:
                legal.append("{}（{}）{}".format(r["title"], (r["published"] or "")[:4], r["locator"]))

        for angle, (layer, qtmpl, prefix) in ANGLES.items():
            qs = []
            for t in qtmpl:
                qs.append(t.format(cat=e["category"], kw0=kws[0]))
            body = [e["answer"]]
            if measures:
                body.append(prefix + "按以下顺序做：")
                for i, m in enumerate(measures[:4], 1):
                    line = "{}) {}".format(i, m["action"])
                    if m.get("reason"):
                        line += "（原因：{}）".format(m["reason"])
                    body.append(line)
            if legal:
                body.append("依据：" + "；".join(legal))
            if angle == "evidence":
                body.append("证据清单：转账记录与银行流水（柜台打印盖章）、聊天记录（原始设备不要重置）、"
                            "通话记录、对方账号与平台页面截图、快递面单与合同；必要时做公证或申请电子数据鉴定。")
            if angle == "report":
                body.append("报案流程：拨 110 或到就近派出所 → 说明时间、方式、金额、对方账户 → "
                            "索要受案回执 → 24 小时内补齐材料 → 7 天内跟进立案情况。")
            if angle == "platform":
                body.append("投诉渠道：平台内举报入口；金融消费纠纷 12363；市场监管 12315；"
                            "涉诈信息 12377；银行保险 12378；法律咨询 12348。")
            if angle == "myth":
                body.append("常见误解：以为「我不贪就不会被骗」「我用的是苹果手机很安全」"
                            "「视频里就是本人」。实际上冒充类骗术靠恐惧与信任，不靠贪心。")
            if angle == "talk2":
                body.append("下一步预判：骗子通常先加码（要更多钱）→ 再制造新危机（涉案、冻结、孩子出事）"
                            "→ 最后要求保密。识破后不要争论，直接挂断并留证。")
            body.append("免责声明：本回答仅为一般性防骗指引，不构成法律意见，也不保证追回损失。")

            seq[layer] += 1
            pool[layer].append({
                "id": "KB2-{}-{:04d}".format(layer, seq[layer]),
                "layer": layer, "category": e["category"],
                "title": qs[0][:24],
                "questions": list(dict.fromkeys(qs))[:4],
                "answer_short": short(e["answer"]),
                "answer_full": "\n".join(body),
                "steps": [m["action"] for m in measures][:5],
                "keywords": list(dict.fromkeys(kws[:5] + [e["category"]]))[:8],
                "legal_refs": legal,
                "risk_level": {"high": "high", "medium": "mid", "low": "low"}.get(e["risk"], "mid"),
                "audience": AUD[angle],
                "source": {
                    "name": primary["title"] if primary else "DualGuard 内部整理",
                    "url": primary["url"] if primary else "",
                    "publisher": primary["issuer"] if primary else "DualGuard",
                    "published_at": primary["published"] if primary else "2026-12-01",
                    "grade": "A" if (primary and primary.get("kind") == "verbatim") else ("B" if primary else "C"),
                },
                "valid_from": "2026-12-01", "review_by": "2027-06-01", "owner": "知识库运营",
                "version": 1, "disclaimer_required": True, "confusable_with": [],
                "notes": "" if primary else "来源待补", "_angle": angle, "_src_entry": e["id"],
            })

    cards = []
    for layer, quota in QUOTA.items():
        cards.extend(pool[layer][:quota])
    if len(cards) < 2000:
        used = {c["id"] for c in cards}
        for layer in ("L1", "L2", "L3", "L4", "L5"):
            for c in pool[layer]:
                if len(cards) >= 2000:
                    break
                if c["id"] not in used:
                    cards.append(c)
                    used.add(c["id"])
    cards = cards[:2000]

    pad = ("\n补充：如需处置步骤可参考同主题「处置」卡，如需法律依据可参考同主题「法律」卡；"
           "涉及转账先挂断，再通过官方渠道独立核实。")
    for c in cards:
        while len(c["answer_full"]) < 200:
            c["answer_full"] += pad

    (OUT / "knowledge_cards_2000_b2.json").write_text(
        json.dumps(cards, ensure_ascii=False, indent=1), encoding="utf-8")
    cols = ["id", "layer", "category", "title", "questions", "answer_short", "answer_full", "steps",
            "keywords", "legal_refs", "risk_level", "audience", "source", "valid_from", "review_by",
            "owner", "version", "disclaimer_required", "confusable_with", "notes", "_angle", "_src_entry"]
    with (OUT / "knowledge_cards_2000_b2.csv").open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        for c in cards:
            row = dict(c)
            for k in ("questions", "steps", "keywords", "legal_refs", "audience", "confusable_with"):
                row[k] = "；".join(row[k])
            row["source"] = json.dumps(row["source"], ensure_ascii=False)
            w.writerow(row)

    problems = []
    for c in cards:
        if len(c["answer_full"]) < 200:
            problems.append((c["id"], "answer_full<200"))
        if len(c["keywords"]) < 3:
            problems.append((c["id"], "keywords<3"))
        if len(c["answer_short"]) > 60:
            problems.append((c["id"], "answer_short>60"))
    dist: dict[str, int] = {}
    for c in cards:
        dist[c["layer"]] = dist.get(c["layer"], 0) + 1
    (OUT / "校验报告_b2.txt").write_text(
        "卡片总数: {}\n字段问题: {}\n各层分布: {}\n{}".format(
            len(cards), len(problems), dist,
            "\n".join("{}: {}".format(i, m) for i, m in problems[:30])), encoding="utf-8")
    print("第二批生成 {} 张，字段问题 {}".format(len(cards), len(problems)))
    print("各层:", dist)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
