# -*- coding: utf-8 -*-
"""防骗问答门面（`/api/qa/*`）的检索层。

背景（2号 2026-12-08 18:40 定案）：
    前端「防骗知识库」页调的是上游监控台的契约（`/api/qa/health|suggestions|agent`），
    我这边只有 `/api/kb` 的卡片数据。定案是 **保留 `/api/qa/*` 当门面、`/api/kb` 当数据源**：
    · suggestions —— 用 kb 出 10 个问题 chip
    · agent —— 先返回固定答案 + 出处 id，不接模型，页面标「演示态」
    · health —— `{ok, kb_items, counts, layers}`

这一层只做「关键词 → 知识卡」的确定性匹配，故意不碰任何模型：
赛场上没有网络也能跑，答案永远可溯源到 `data/kb.json` 里的 id。
"""

from __future__ import annotations

from typing import Any

# 每张卡的"用户可能怎么说"——比 title 更像真人提问，也用来做检索命中。
# 关键词刻意做成"骗子话术里会出现的词"，不是学术名词。
ALIASES: dict[str, tuple[str, ...]] = {
    "kb-gongjianfa": ("公检法", "公安", "警察", "检察院", "法院", "涉案", "洗钱", "安全账户",
                      "配合调查", "通缉", "资金清查", "传票"),
    "kb-kefu": ("客服", "退款", "订单", "快递", "理赔", "商品有问题", "双倍赔偿", "店铺"),
    "kb-shuadan": ("刷单", "返利", "兼职", "垫付", "做任务", "点赞", "小额返现"),
    "kb-zhuzipan": ("杀猪盘", "交友", "网恋", "投资", "带你赚钱", "导师", "平台充值", "虚拟币"),
    "kb-ai-face": ("换脸", "视频", "AI", "本人", "deepfake", "合成", "数字人"),
    "kb-ai-voice": ("克隆", "声音", "语音", "打电话", "亲人", "孩子", "救急", "模仿"),
    "kb-share-screen": ("共享屏幕", "远程", "向日葵", "ToDesk", "TeamViewer", "投屏", "控制"),
    "kb-code": ("验证码", "短信码", "转账口令", "动态码", "报给我", "念一下"),
    # 2026-12-09 12:40 补：真人最常问的两句（"被骗了怎么办""我已经转了"）原来全落在
    # "未命中"里，不是因为知识库没有这张卡，而是没有哪张卡的别名接得住它。
    "kb-after-scam": ("被骗", "上当了", "已经转", "转出去了", "钱转走", "追回", "能追回",
                      "报案", "报警", "怎么处理", "96110", "止损", "冻结"),
}

# 寒暄：用户第一句往往是"你好"，不是查询。直接回"未命中"很像坏掉，
# 这里给一段引导 + 三张卡当 chip（不编造命中，topic.id 记作 greeting）。
GREETINGS: tuple[str, ...] = ("你好", "您好", "在吗", "在么", "嗨", "哈喽", "hello", "hi")

# 每一层的短名（页面 chip 与 meta 行都会显示）
LAYER_NAME: dict[str, str] = {
    "public_security": "冒充公检法",
    "customer_service": "冒充客服",
    "part_time_job": "刷单返利",
    "investment": "交友投资",
    "ai_face": "AI 换脸",
    "voice_clone": "AI 克隆声音",
    "screen_share": "共享屏幕",
    "code": "验证码/口令",
    "after_scam": "已经被骗",
    "greeting": "怎么问",
}

GREETING_SHORT = "我在。说说你遇到的情况，我帮你对一下是不是骗局。"
GREETING_BODY = (
    "直接描述就行：谁联系你的、让你做什么、有没有让你转钱/报验证码/共享屏幕。\n"
    "也可以点下面几个常见问题。已经转了钱的，先看「已经被骗了怎么办」，"
    "30 分钟内是止付黄金期。"
)


def layer_of(item: dict) -> tuple[str, str]:
    """取这张卡的主层（第一个标签）与中文名。"""
    tags = item.get("tags") or []
    key = str(tags[0]) if tags else ""
    return key, LAYER_NAME.get(key, key)


def score(item: dict, question: str) -> float:
    """命中打分：别名命中 3 分/个，标题字符重合 0.2 分/字。

    注意：**不要**给"正文里出现关键词"加分——正文是这张卡自己的内容，与问题无关，
    加了分会让任何一句不相关的话都撞上第一张卡（实测"今天天气"被判成冒充公检法）。
    """
    q = (question or "").strip().lower()
    if not q:
        return 0.0
    s = 0.0
    for kw in ALIASES.get(str(item.get("id")), ()):
        if kw.lower() in q:
            s += 3.0
    title = str(item.get("title") or "")
    s += 0.2 * sum(1 for ch in set(title) if ch and ch in q)
    return s


def best_match(items: list[dict], question: str) -> tuple[dict | None, float]:
    if not items:
        return None, 0.0
    ranked = sorted(((score(it, question), it) for it in items), key=lambda x: -x[0])
    top_score, top_item = ranked[0]
    # 阈值：单一别名命中（3 分）就算命中；只靠标题字符碰巧重合的不算
    if top_score < 2.5:
        return None, top_score
    return top_item, top_score


def confidence_of(top_score: float) -> float:
    """把打分折成 0~1 的置信度（页面按 0.75 画"高置信"徽标）。"""
    if top_score <= 0:
        return 0.2
    return round(min(0.95, 0.45 + 0.08 * min(top_score, 6.0)), 2)


NOT_FOUND_SHORT = "这个问题知识库里还没有对应的卡片。"
NOT_FOUND_BODY = (
    "可以换个说法再问一次，或者直接描述你遇到的场景（谁打来的、让你做什么、有没有让你转账）。\n"
    "拿不准的时候先别转钱、别报验证码，拨 96110 让人工核实。"
)
# 2026-12-09 12:36 主人要求去掉这条黄条：页面 if (payload.notice) 才渲染，
# 所以给空串就是不显示。文案常量留着（前端要恢复只改这一行）。
DEMO_NOTICE = ""


def is_greeting(question: str) -> bool:
    """只认"短且只有寒暄"的问句，避免"你好，我被骗了"被当成打招呼。

    做法：把寒暄词与标点从问句里剥掉，**剩下的字不超过 2 个**才算寒暄。
    第一版只判长度 ≤8 且含寒暄词，结果"你好，我被骗了"（7 字）被吞成 greeting，
    正好吞掉最该答的那句。
    """
    q = (question or "").strip().lower()
    if not q or len(q) > 12:
        return False
    core = q
    for g in GREETINGS:
        core = core.replace(g, "")
    core = core.strip("。！？!?~～…,，、 \t")
    return len(core) <= 2 and any(g in q for g in GREETINGS)


def answer_payload(items: list[dict], question: str, latency_ms: int) -> dict[str, Any]:
    """拼出前端要的形状（见 前端整合V3\\web\\monitor-live.js 的 qaAnswerNode）。"""
    if is_greeting(question):
        return {
            "answer_short": GREETING_SHORT,
            "answer_body": GREETING_BODY,
            "steps": [],
            "sources": ["DualGuard 防骗知识库"],
            "related_queries": [it["title"] for it in items[:3]],
            "risk_flags": [],
            "confidence": 0.9,
            "latency_ms": latency_ms,
            "notice": DEMO_NOTICE,
            "topic": {"id": "greeting", "layer": "greeting", "layer_name": LAYER_NAME["greeting"]},
            "agent": {"mode": "local", "model": "", "demo": True},
        }
    item, top = best_match(items, question)
    if item is None:
        return {
            "answer_short": NOT_FOUND_SHORT,
            "answer_body": NOT_FOUND_BODY,
            "steps": [],
            "sources": ["DualGuard 防骗知识库"],
            "related_queries": [it["title"] for it in items[:3]],
            "risk_flags": ["not_found"],
            "confidence": confidence_of(top),
            "latency_ms": latency_ms,
            "notice": DEMO_NOTICE,
            "agent": {"mode": "local", "model": "", "demo": True},
        }

    layer, layer_name = layer_of(item)
    body = str(item.get("body") or "").strip()
    return {
        "answer_short": str(item.get("title") or ""),
        "answer_body": body,
        "steps": [],
        "sources": [f"防骗知识库 · {item.get('id')}"],
        "related_queries": [
            it["title"] for it in items if it.get("id") != item.get("id")
        ][:3],
        "risk_flags": [],
        "confidence": confidence_of(top),
        "latency_ms": latency_ms,
        "notice": DEMO_NOTICE,
        "topic": {"id": item.get("id"), "layer": layer, "layer_name": layer_name},
        "agent": {"mode": "local", "model": "", "demo": True},
    }
