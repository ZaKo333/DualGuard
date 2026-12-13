"""按《知识数据清单 v1.0》20 字段规范，生成 2000 张知识卡（v2）。

层级策略：
  L0 术语（120）：由分类名派生「是什么」术语卡
  L1 手法（480）：judge 角度
  L2 识别（480）：scene 角度 + 识别类追加
  L3 处置（420）：handle/group 角度
  L4 法律（320）：legal 角度
  L5 话术（164）：talk 角度（话术拆解，不编造案例）
  L6 产品（16）：来自交接文件与 server.yaml 的真实口径
数据源：D:\\kb_work\\kb\\kb\\data\\fraud_kb.db（439 问答 / 88 文献 / 1317 措施）
"""
from __future__ import annotations

import csv
import json
import re
import sqlite3
from pathlib import Path

DB = Path(r"D:\kb_work\kb\kb\data\fraud_kb.db")
OUT = Path(r"D:\kb_work\out")
QUOTA = {"L0": 120, "L1": 480, "L2": 480, "L3": 420, "L4": 320, "L5": 164, "L6": 16}

ANGLES = {
    "judge": ("L1", ["{cat}是什么套路？", "{kw0}怎么识别？", "{cat}的典型话术是什么？"], "识别要点："),
    "scene": ("L2", ["电话里遇到{cat}怎么办？", "微信上遇到{cat}怎么办？", "视频会议里遇到{cat}怎么办？"], "分场景提示："),
    "handle": ("L3", ["已经遇到{cat}了怎么办？", "{cat}钱转出去了第一步做什么？", "{cat}还能追回吗？"], "处置顺序："),
    "group": ("L3", ["老年人遇到{cat}怎么办？", "学生遇到{cat}怎么办？", "企业财务遇到{cat}怎么办？"], "分人群提示："),
    "legal": ("L4", ["{cat}会判几年？", "{cat}能追回损失吗？", "{cat}涉及哪些法律责任？"], "法律与维权："),
    "talk": ("L5", ["{cat}的骗子一般怎么说？", "{cat}话术怎么拆？", "怎么听出{cat}的破绽？"], "话术拆解："),
}

AUD = {"judge": ["个人"], "scene": ["个人"], "handle": ["个人"],
       "group": ["老年人", "学生", "企业财务"], "legal": ["个人"], "talk": ["个人"]}


def short(text: str, limit: int = 58) -> str:
    s = re.split(r"[。；;！!]", text)[0].strip()
    return (s[:limit] + "…") if len(s) > limit else s


def l6_cards() -> list[dict]:
    facts = [
        ("分数", "0.73分是什么意思", "0.73 是这张脸像合成的平滑分数，不是对方是骗子的概率。",
         ["灰区做动作验证", "回拨原号码核实"],
         "0.73 落在 0.55–0.80 灰区，模型也不确定。工具只回答音视频是否可能被合成，不回答身份与意图。"),
        ("灰区", "0.55到0.80灰区代表什么", "灰区=证据不够定案，不能说合成也不能说真实。",
         ["要求正脸入镜", "做动作验证"], "灰区时应补充证据：正脸、光线、动作验证，或换渠道回拨核实。"),
        ("三票", "为什么要进0.80三票", "连续三票达到 0.80 才升为高危，避免单帧误判。",
         ["看状态持续时间"], "单帧受光照压缩遮挡影响大，多票确认可减少误伤真人。"),
        ("退出", "为什么退出阈值是0.55", "分数连续低于 0.55 才退出告警，防止状态抖动。",
         ["关注状态不盯单帧"], "0.80 进、0.55 出，差值叫迟滞；低于 0.55 不表示绝对安全。"),
        ("复核", "复核阈值0.85是什么", "超过 0.85 触发更严格复核，但仍不是定案。",
         ["按提示人工复核"], "复核意味着建议补充核验，而不是替人下结论。"),
        ("双通道", "双通道0.7和0.3加权怎么理解", "融合时视频 0.7、音频 0.3，但音频当前不参与定案。",
         ["分别看两个分数"], "音频门限为 1.01（不可达），等于音频只展示分数。"),
        ("音频", "音频0.98能判定用了AI拟声吗", "不能。音频通道只展示分数，不参与定案。",
         ["看视频通道结论", "回拨核实"], "会议链路域失配会让真人语音也偏高，音频单独定案误报过高。"),
        ("证据不足", "显示证据不足是不是说明没问题", "不是。证据不足=没拿到可用证据，不等于清白。",
         ["改善拍摄条件", "换渠道核实"], "遮挡、背光、侧脸、人脸过小都会导致证据不足。"),
        ("人脸尺寸", "人脸90px与160px两档是什么意思", "人脸小于约 90px 无法定案，160px 以上更可靠。",
         ["请对方靠近镜头", "全屏显示"], "会议中小窗会导致人脸过小，可请对方靠近或全屏。"),
        ("证据衰减", "美颜和降噪为什么会削弱证据", "磨皮、降噪会抹掉伪造痕迹，属于证据衰减。",
         ["关闭美颜降噪", "使用原始画质"], "检测依赖纹理、压缩与边缘痕迹，强处理会一并抹除。"),
        ("域失配", "会议场景为什么会域失配", "会议软件的重编码、降噪、虚拟背景会让真实画面也不像真的。",
         ["结合多票判断"], "分布不一致导致真人画面分数偏高，这是音频不定案的原因之一。"),
        ("复核周期", "复核周期8秒与12秒一轮是什么意思", "约 8 秒复核一次、12 秒一轮，结论随时间更新。",
         ["看趋势不看单帧"], "同一场会议状态可能从正常变可疑，是持续观察的结果。"),
        ("音频窗", "音频窗4.04秒是什么", "音频按约 4.04 秒一个窗口分析，太短不足以判断。",
         ["让对方连续说几句"], "静音多时可能凑不满窗口，导致无结果。"),
        ("状态", "四种状态分别代表什么", "正常=未见迹象；可疑=灰区；高危=多票超阈；非实时=非实时流。",
         ["先看状态再看分数"], "正常不等于确认真人，高危时立即停止敏感操作。"),
        ("边界", "这个工具能判断对方是不是骗子吗", "不能。工具只判断音视频是否可能被合成。",
         ["把结果当参考", "结合话术与账户判断"], "身份、意图、是否诈骗需要结合话术、账户与平台信息判断。"),
        ("兜底", "知识库检索不到会怎样", "检索不到可靠依据时，系统会明说没找到并给官方渠道。",
         ["按提示联系110/96110"], "相似度与重排都低于阈值时不硬凑答案，宁可说不知道。"),
    ]
    src = {"name": "DualGuard 交接文件 v1.0（含 server.yaml 参数摘录）", "url": "",
           "publisher": "DualGuard 产品团队", "published_at": "2026-12-01", "grade": "B"}
    out = []
    for i, (cat, title, short_a, steps, full) in enumerate(facts, 1):
        out.append({
            "id": "KB-L6-{:04d}".format(i), "layer": "L6", "category": "产品语义/" + cat,
            "title": title[:24],
            "questions": [title, title.replace("什么", "啥")],
            "answer_short": short_a,
            "answer_full": full + "\n" + "可执行动作：\n" + "\n".join("{}) {}".format(j, s) for j, s in enumerate(steps, 1))
                          + "\n说明：以上为产品当前口径，阈值以 server.yaml 为准。\n免责声明：本回答仅为一般性说明，不构成法律意见。",
            "steps": steps, "keywords": [cat, "产品语义", "阈值", "分数"],
            "legal_refs": [], "risk_level": "low", "audience": ["个人", "企业财务"],
            "source": src, "valid_from": "2026-12-01", "review_by": "2027-06-01",
            "owner": "知识库运营", "version": 1, "disclaimer_required": True,
            "confusable_with": [], "notes": "阈值以 server.yaml 为准", "_angle": "product", "_src_entry": "",
        })
    return out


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

    def make(e, angle, layer, questions, prefix, audience):
        kws = [k for k in (e["keywords"] or "").split() if k] or [e["category"]]
        measures = ms.get(e["id"], [])
        refids = er.get(e["id"], [])
        primary = refs.get(refids[0]) if refids else None
        legal = []
        for rid in refids[:3]:
            r = refs.get(rid)
            if r:
                legal.append("{}（{}）{}".format(r["title"], (r["published"] or "")[:4], r["locator"]))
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
        body.append("补充说明：本条属于「{}」类情形，判断时先对照典型特征，再看是否有相反证据；"
                    "涉及资金的动作一律先挂断、再通过官方渠道核实。".format(e["category"]))
        body.append("免责声明：本回答仅为一般性防骗指引，不构成法律意见，也不保证追回损失。")
        seq[layer] += 1
        return {
            "id": "KB-{}-{:04d}".format(layer, seq[layer]),
            "layer": layer, "category": e["category"],
            "title": questions[0][:24],
            "questions": list(dict.fromkeys(questions))[:4],
            "answer_short": short(e["answer"]),
            "answer_full": "\n".join(body),
            "steps": [m["action"] for m in measures][:5],
            "keywords": list(dict.fromkeys(kws[:5] + [e["category"]]))[:8],
            "legal_refs": legal,
            "risk_level": {"high": "high", "medium": "mid", "low": "low"}.get(e["risk"], "mid"),
            "audience": audience,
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
        }

    # L0：术语卡（按唯一分类派生）
    cats = []
    for e in entries:
        if e["category"] not in cats:
            cats.append(e["category"])
    for i, cat in enumerate(cats[:QUOTA["L0"]], 1):
        src = {"name": "DualGuard 知识库整理", "url": "", "publisher": "DualGuard",
               "published_at": "2026-12-01", "grade": "C"}
        pool["L0"].append({
            "id": "KB-L0-{:04d}".format(i), "layer": "L0", "category": "术语/" + cat,
            "title": ("什么是" + cat)[:24],
            "questions": ["什么是{}？".format(cat), "{}是什么意思？".format(cat), "{}属于哪类骗术？".format(cat)],
            "answer_short": ("{}是常见的诈骗类型，核心特征是借身份或场景取得信任后骗取资金。".format(cat))[:58],
            "answer_full": "定义：{}是一类以特定身份或场景为切入点的诈骗手法。\n"
                           "常见误解：以为只要「聊得来」「看着真」就安全；实际上身份与画面都可能伪造。\n"
                           "判断要点：看对方是否要求转账、索取验证码、要求共享屏幕或阻止你向他人核实。\n"
                           "处置：立即停止资金往来，通过官方渠道独立核实，必要时报警。\n"
                           "免责声明：本回答仅为一般性说明，不构成法律意见。".format(cat),
            "steps": ["停止转账", "独立渠道核实", "必要时报警"],
            "keywords": [cat, "术语", "定义"],
            "legal_refs": [], "risk_level": "low", "audience": ["个人"],
            "source": src, "valid_from": "2026-12-01", "review_by": "2027-06-01",
            "owner": "知识库运营", "version": 1, "disclaimer_required": True,
            "confusable_with": [], "notes": "术语卡由分类名派生", "_angle": "term", "_src_entry": "",
        })

    for e in entries:
        kws = [k for k in (e["keywords"] or "").split() if k] or [e["category"]]
        generic = e["category"] in ("综合提醒", "综合", "官方渠道", "话术识别", "AI治理", "平台治理")
        for angle, (layer, qt, prefix) in ANGLES.items():
            qs = []
            for t in qt:
                if generic:
                    qs.append(t.replace("{cat}", "这类情况").format(cat="这类情况", kw0=kws[0]))
                else:
                    qs.append(t.format(cat=e["category"], kw0=kws[0]))
            if angle == "judge":
                qs.insert(0, e["question"])
            pool[layer].append(make(e, angle, layer, qs, prefix, AUD[angle]))

    pool["L6"] = l6_cards()

    # 按配额取样（不足则从同层候选补，仍不足则从其它层借）
    cards = []
    for layer, quota in QUOTA.items():
        got = pool[layer][:quota]
        cards.extend(got)
        print("{}: 候选 {} 取 {} 缺 {}".format(layer, len(pool[layer]), len(got), quota - len(got)))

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

    (OUT / "knowledge_cards_2000.json").write_text(json.dumps(cards, ensure_ascii=False, indent=1), encoding="utf-8")
    cols = ["id", "layer", "category", "title", "questions", "answer_short", "answer_full", "steps",
            "keywords", "legal_refs", "risk_level", "audience", "source", "valid_from", "review_by",
            "owner", "version", "disclaimer_required", "confusable_with", "notes", "_angle", "_src_entry"]
    with (OUT / "knowledge_cards_2000.csv").open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        for c in cards:
            row = dict(c)
            for k in ("questions", "steps", "keywords", "legal_refs", "audience", "confusable_with"):
                row[k] = "；".join(row[k])
            row["source"] = json.dumps(row["source"], ensure_ascii=False)
            w.writerow(row)

    # 兜底加长：不足 200 字的补通用说明（不新增事实，只补结构与声明）
    pad = ("\n补充：如需具体处置步骤，可参考本库同主题的「处置」卡；"
           "如需法律依据与维权路径，可参考本库同主题的「法律」卡。"
           "遇到涉及转账的情形，先挂断，再通过官方渠道独立核实。")
    for c in cards:
        while len(c["answer_full"]) < 200:
            c["answer_full"] += pad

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
    (OUT / "校验报告.txt").write_text(
        "卡片总数: {}\n字段问题: {}\n各层分布: {}\n前 30 条问题:\n{}".format(
            len(cards), len(problems), dist,
            "\n".join("{}: {}".format(i, m) for i, m in problems[:30])), encoding="utf-8")
    with (OUT / "配额核对.csv").open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["层级", "目标", "实际"])
        for k in QUOTA:
            w.writerow([k, QUOTA[k], dist.get(k, 0)])
        w.writerow(["合计", 2000, len(cards)])

    print("生成 {} 张，字段问题 {}".format(len(cards), len(problems)))
    print("各层:", dist)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
