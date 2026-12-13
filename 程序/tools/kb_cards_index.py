# -*- coding: utf-8 -*-
"""把两份外部知识卡（各 2000 张，共 4000）整理成一份可检索索引。

来源（已拷进仓库，见 `程序/data/kb_cards/`）：
    batch1/knowledge_cards_2000.json      2000 张，22 字段
    batch2/knowledge_cards_2000_b2.json   2000 张，同构

产出：
    `程序/data/kb_cards/index.json`  —— {version, count, layers, items[]}
    每项只保留检索与作答要用的字段，并去掉空值：
        id / layer / category / title / questions / keywords / risk_level
        short / full / steps / legal_refs / audience / source / owner / version

用法：
    python tools/kb_cards_index.py --build          # 生成索引
    python tools/kb_cards_index.py --stats          # 只看统计
    python tools/kb_cards_index.py --query "刷单被骗了怎么办" [-k 3]
    python tools/kb_cards_index.py --selftest       # 12 条抽样问句，看 hit@1

检索是纯关键词（标题/关键词/问句三档加权 + 二元组兜底），不碰模型、不联网，
与 `server/core/qa_faq.py` 的设计取向一致：答案永远能溯源到卡 id。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent                      # 程序/
DATA = ROOT / "data" / "kb_cards"
OUT = DATA / "index.json"
FIELDS = ("id", "layer", "category", "title", "questions", "keywords", "risk_level",
          "short", "full", "steps", "legal_refs", "audience", "source", "owner", "version")

# 中文不做分词：用二元组 + 关键词直接命中，够用且不需要依赖
_KEEP = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]+")


def _norm(x) -> str:
    return re.sub(r"\s+", "", str(x or "")).lower()


def _bigrams(text: str) -> set[str]:
    t = _norm(text)
    return {t[i:i + 2] for i in range(len(t) - 1)} if len(t) > 1 else {t}


def _load(path: Path) -> list[dict]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    items = raw.get("items") if isinstance(raw, dict) else raw
    return list(items or [])


def build() -> dict:
    merged: dict[str, dict] = {}
    for name in ("batch1/knowledge_cards_2000.json", "batch2/knowledge_cards_2000_b2.json"):
        path = DATA / name
        if not path.exists():
            sys.exit(f"[ERR] 缺文件 {path}")
        for it in _load(path):
            cid = str(it.get("id") or "").strip()
            if not cid:
                continue
            if cid in merged:                     # 同 id 只留第一份（批次一优先）
                continue
            row = {}
            for f in FIELDS:
                v = it.get(f)
                if f == "id":
                    row[f] = cid
                elif f in ("questions", "keywords", "steps", "legal_refs"):
                    row[f] = [str(x).strip() for x in (v or []) if str(x).strip()]
                elif f == "title":
                    row[f] = str(v or "").strip()
                else:
                    row[f] = v if v not in (None, "", [], {}) else None
            merged[cid] = {k: v for k, v in row.items() if v not in (None, "", [], {})}

    items = list(merged.values())
    layers: dict[str, int] = {}
    for it in items:
        layers[str(it.get("layer") or "?")] = layers.get(str(it.get("layer") or "?"), 0) + 1
    payload = {
        "version": "kb-cards-2026-12-13",
        "count": len(items),
        "layers": dict(sorted(layers.items())),
        "source": ["batch1/knowledge_cards_2000.json", "batch2/knowledge_cards_2000_b2.json"],
        "items": items,
    }
    DATA.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    return payload


def load_index() -> dict:
    if not OUT.exists():
        return build()
    return json.loads(OUT.read_text(encoding="utf-8"))


_IDF_CACHE: dict[str, float] = {}


def _idf(index: dict) -> dict[str, float]:
    """二元组 idf：全库出现得越多权重越低（"电话""转账"这种在本库里很常见）。"""
    if _IDF_CACHE:
        return _IDF_CACHE
    import math
    df: dict[str, int] = {}
    n = 0
    for it in index["items"]:
        n += 1
        bag = set()
        for text in [it.get("title") or ""] + list(it.get("questions") or []) + list(it.get("keywords") or []):
            bag |= _bigrams(text)
        for b in bag:
            df[b] = df.get(b, 0) + 1
    for b, c in df.items():
        _IDF_CACHE[b] = math.log(1.0 + n / (1.0 + c))
    return _IDF_CACHE


def search(q: str, k: int = 3, index: dict | None = None) -> list[dict]:
    """返回 [{id,title,layer,short,score,why}]，按分数降序。

    评分 = 查询二元组在卡片文本上的 idf 加权覆盖 + 整串命中加成：
        · 覆盖：sum(idf[b] for b in 查询∧卡片)，除以 sqrt(查询长度) 抑制长问句刷分
        · 加成：查询整串出现在 title/questions 里 +6，出现在 keywords 里 +3
    """
    index = index or load_index()
    idf = _idf(index)
    qn = _norm(q)
    qb = _bigrams(q)
    qmass = sum(idf.get(b, 1.0) for b in qb) or 1.0
    scored = []
    for it in index["items"]:
        title = _norm(it.get("title"))
        kws = [_norm(x) for x in it.get("keywords") or []]
        qs = [_norm(x) for x in it.get("questions") or []]
        card_b = set()
        for text in [it.get("title") or ""] + list(it.get("questions") or []) + list(it.get("keywords") or []):
            card_b |= _bigrams(text)
        shared = qb & card_b
        if not shared:
            continue
        # 余弦式归一：分子按 idf 加权，分母对"卡片文本量 × 查询文本量"开方，
        # 否则厚法条卡（关键词一大把）会把短问句的专属词（如"验证码"）盖过去。
        card_mass = sum(idf.get(b, 1.0) for b in card_b) or 1.0
        cover = sum(idf.get(b, 1.0) for b in shared) / ((qmass * card_mass) ** 0.5) * 10.0
        why, bonus = ["cover"], 0.0
        if title and (title in qn or qn in title):
            bonus += 6
            why.append("title")
        for s in qs:
            if s and (s in qn or qn in s):
                bonus += 6
                why.append("q")
                break
        for kw in kws:
            if kw and len(kw) >= 2 and kw in qn:
                bonus += 3
                why.append("kw:" + kw[:6])
                break
        score = cover + bonus
        if score > 0.4:
            scored.append({"id": it["id"], "title": it.get("title"), "layer": it.get("layer"),
                           "short": it.get("short"), "score": round(score, 2), "why": why[:3]})
    scored.sort(key=lambda r: (-r["score"], r["id"]))
    return scored[:k]


SELFTEST = [
    ("领导在微信上让我转账，还说别告诉别人", ("冒充熟人领导", "转账通则")),
    ("公检法打电话说我涉嫌洗钱，要我把钱转到安全账户", ("冒充公检法",)),
    ("客服说我买的商品有问题要双倍赔偿", ("冒充客服退款",)),
    ("刷单兼职说做任务能返利，结果让我先垫付", ("刷单返利", "兼职诈骗", "虚假招聘")),
    ("网友带我投资虚拟币，说稳赚不赔", ("虚假投资理财", "网络交友")),
    ("视频里是我老板的脸，让我打款", ("AI换脸冒充亲友", "AI换脸视频会议")),
    ("我妈打电话哭着要钱，声音一模一样", ("AI换声冒充领导", "AI语音克隆", "AI换声")),
    ("对方让我共享屏幕，说帮我操作退款", ("屏幕共享与验证码",)),
    ("有人打电话要我把验证码报给他", ("屏幕共享与验证码",)),
    ("我已经转账了，钱还能追回来吗", ("被骗止损",)),
    ("AI 换脸视频怎么分辨真假", ("AI内容识别", "AI检测原理", "AI换脸")),
    ("冒充孙子说出事了要赔偿金", ("冒充熟人领导", "老年人专项")),
]


def selftest() -> int:
    index = load_index()
    hit = 0
    for q, want in SELFTEST:
        top = search(q, k=3, index=index)
        ok = bool(top) and any(t.get("layer") and t.get("id") for t in top) and \
            any(t["id"] and t.get("cat", "") in want for t in top)
        # cat 不在 search 返回里 → 回查一次
        if top and not ok:
            ids = {t["id"] for t in top}
            cats = {it["id"]: (it.get("category") or "") for it in index["items"] if it["id"] in ids}
            ok = any(c in want for c in cats.values())
        hit += 1 if ok else 0
        flag = "ok  " if ok else "MISS"
        print(f"[{flag}] {q}\n        -> {(top[0]['title'] if top else '无命中')}  ({top[0]['score'] if top else 0})")
    print(f"\nhit@3 = {hit}/{len(SELFTEST)}")
    return 0 if hit == len(SELFTEST) else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--build", action="store_true")
    ap.add_argument("--stats", action="store_true")
    ap.add_argument("--query")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("-k", type=int, default=3)
    args = ap.parse_args()

    if args.build:
        p = build()
        print(f"[ok] {OUT}  count={p['count']}  layers={p['layers']}")
    if args.stats or args.build:
        p = load_index()
        print(f"[stats] count={p['count']}  bytes={OUT.stat().st_size}")
        print(f"[stats] layers={p['layers']}")
        print(f"[stats] 带 questions 的 {sum(1 for i in p['items'] if i.get('questions'))} / "
              f"带 legal_refs 的 {sum(1 for i in p['items'] if i.get('legal_refs'))}")
    if args.query:
        for r in search(args.query, k=args.k):
            print(f"  {r['score']:>5}  {r['id']}  {r['title']}  [{r['layer']}]")
    if args.selftest:
        return selftest()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
