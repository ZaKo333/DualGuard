"""诈骗话术规则层（桌宠 P3 的第一层）。

设计原则，按"宁少勿多"来：

1. **规则只判"话术像什么"，不判"这人在说谎"**。它能说的是"这句话命中了公检法类话术的
   三个特征"，不是"这是骗子"。所以上限是 `scam_level=3`（高置信），且**永远不单独触发
   告警文案里的"确认"字样**，只出"疑似"。

2. **强信号单条即 3 级，弱信号要凑两条**。因为单说"安全账户"可能是反诈宣传，单说
   "验证码"可能是正常业务；但"安全账户"+"不许告诉家人"就基本没有正当场景。

3. **不做模糊匹配**。"立案"不能匹配"立法"，"返利"不能匹配"返还"。中文没有词边界，
   所以关键词按"必须整体出现"处理，宁可漏也不误。

4. **规则清单可热改**（`RULES` 是纯数据），语义层失效时这层还得顶住。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Iterable

SCAM_LEVELS = (0, 1, 2, 3)          # 0 无 / 1 泛提醒 / 2 可疑 / 3 高置信


@dataclass(frozen=True)
class Rule:
    """一条话术规则。`strong=True` 表示单独命中就够 3 级。"""

    rule_id: str
    name: str                        # 人话名字（≤8 字，进 message 用）
    category: str                    # 公检法 / 客服退款 / 刷单返利 / 冒充老板 / 屏幕共享 / 验码
    strong: bool
    keywords: tuple[str, ...] = ()
    patterns: tuple[str, ...] = ()   # 正则，谨慎使用
    note: str = ""                   # 为什么这么定（写给人看）


@dataclass
class RuleHit:
    rule_id: str
    name: str
    category: str
    strong: bool
    matched: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "rule_id": self.rule_id,
            "name": self.name,
            "category": self.category,
            "strong": self.strong,
            "matched": list(self.matched),
        }


# ---------------------------------------------------------------- 规则表
# 依据：`鉴真基线测试/话术-四段.txt` 的四段真实话术（公检法/客服/刷单/老板），
# 加上反诈宣传里最常见的三个"硬动作"（转账到安全账户、要验证码、让装远控）。
RULES: tuple[Rule, ...] = (
    # ---- 公检法 ----
    Rule(
        "gjf_identity", "冒充公检法", "公检法", strong=False,
        keywords=("公安局", "刑侦", "检察院", "法院", "警官", "民警", "办案"),
        note="单独出现可能是正常业务，必须配'涉案/立案'一起看",
    ),
    Rule(
        "gjf_case", "涉案恐吓", "公检法", strong=False,
        keywords=("立案", "涉嫌", "洗钱", "犯罪", "通缉", "拘留", "逮捕"),
        note="'立案'不能匹配'立法'，所以按整词出现",
    ),
    Rule(
        "gjf_safe_account", "安全账户", "公检法", strong=True,
        keywords=("安全账户", "资金核查", "验证资金", "转到我们", "转入指定账户"),
        note="正规办案绝无'安全账户'，这是最强单条信号",
    ),
    Rule(
        "gjf_isolation", "要求保密隔离", "公检法", strong=False,
        keywords=("不要告诉", "别告诉", "不要跟家人", "不要联系", "案情保密", "保密协议"),
        note="切断外部核实的典型动作",
    ),
    # ---- 客服退款 ----
    Rule(
        "cs_refund", "客服退款", "客服退款", strong=False,
        keywords=("客服", "理赔", "退款", "质量问题", "快递丢", "包裹丢", "订单异常"),
        note="电商场景常见，本身不是诈骗",
    ),
    Rule(
        "cs_private_channel", "引流私下联系", "客服退款", strong=False,
        keywords=("加个微信", "加你微信", "加QQ", "私聊", "发你链接"),
        note="正规客服不会把人往私聊带",
    ),
    # ---- 刷单返利 ----
    Rule(
        "sd_task", "刷单返利", "刷单返利", strong=False,
        keywords=("刷单", "返利", "佣金", "做任务", "垫付", "刷信誉", "好评返",
                  "提现", "本金", "连单", "多投多赚"),
        note="'返利'不能匹配'返还'，按整词",
    ),
    Rule(
        "sd_deposit", "先垫本金", "刷单返利", strong=False,
        keywords=("先垫", "垫一点", "本金", "垫付", "任务没完成就不能提现"),
        note="'垫本金 + 返利'是刷单的骨架，但单说'本金'也可能是正常理财",
    ),
    Rule(
        "sd_app", "让装陌生 APP", "刷单返利", strong=False,
        keywords=("下载这个APP", "下载APP", "安装包", "扫码下载", "注册一下"),
        note="单独出现可能是正常引导",
    ),
    # ---- 冒充老板 / 领导 ----
    Rule(
        "boss_identity", "冒充老板", "冒充老板", strong=False,
        keywords=("我是你老板", "我是领导", "我是张总", "我是王总", "我是经理"),
        note="配'转账'才升级",
    ),
    Rule(
        "boss_transfer", "要求紧急转账", "转账指令", strong=False,
        keywords=("你先转", "尽快转", "马上转", "打款", "汇款", "走一笔账", "先垫一下",
                  "补签字", "回执", "抓紧时间"),
        patterns=(r"(领导|老板|经理).{0,10}(转账|打款|汇款)",),
        note="单说'转账'不算（'我明天给你转账'太常见），必须带'领导/老板/经理'的语境",
    ),
    # ---- 硬动作（跨类别，单独即 3 级）----
    Rule(
        "act_remote", "要求屏幕共享/远控", "屏幕共享", strong=True,
        keywords=("屏幕共享", "共享屏幕", "远程协助", "向日葵", "ToDesk", "AnyDesk",
                  "teamviewer", "远程控制"),
        note="骗子用它看验证码和转账界面",
    ),
    Rule(
        "act_code", "索要验证码", "验码", strong=True,
        keywords=("把验证码", "验证码念", "念验证码", "验证码发我", "验证码是多少",
                  "说一下验证码", "提供验证码", "告诉我验证码", "短信码念", "动态码念",
                  "报一下验证码", "验证码给我"),
        note="必须是'索要'语义；单说'验证码'不算——正常人自己也天天收到验证码",
    ),
    Rule(
        "act_bank", "索要银行卡信息", "验码", strong=False,
        keywords=("卡号", "银行卡号", "身份证号", "余额", "开户行", "支付密码", "银行卡密码"),
        note="配'验证码'或'安全账户'才算强；单说可能是正常核对",
    ),
)

_COMPILED: list[tuple[Rule, list[re.Pattern[str]]]] = [
    (r, [re.compile(p) for p in r.patterns]) for r in RULES
]


def _norm(text: str) -> str:
    """去掉空白和句读，让"安全 账户"也能命中；不做同音/近义替换（误报成本太高）。"""
    return re.sub(r"[\s，。、！？；：,.!?;:~～…—\-（）()「」『』“”\"'']+", "", text or "")


def match(text: str) -> list[RuleHit]:
    """返回命中的所有规则（按 strong 优先、命中数多者在前）。"""
    norm = _norm(text)
    if not norm:
        return []
    hits: list[RuleHit] = []
    for rule, pats in _COMPILED:
        matched: list[str] = []
        for kw in rule.keywords:
            if kw and kw in norm:
                matched.append(kw)
        for pat in pats:
            m = pat.search(norm)
            if m:
                matched.append(m.group(0))
        if matched:
            hits.append(RuleHit(rule.rule_id, rule.name, rule.category, rule.strong, matched))
    hits.sort(key=lambda h: (h.strong, len(h.matched)), reverse=True)
    return hits


def level_of(hits: Iterable[RuleHit]) -> int:
    """0~3。

    判据按"越来越像"排列，任何一条成立即 3 级：
      - 命中强信号（安全账户 / 远控 / 要验证码）；
      - 命中 **≥2 条不同规则**（四个真实话术脚本都落在这里）；
      - 关键词命中 **≥4 处**（一句话里凑齐这么多特征，日常对话极罕见）。
    单条弱信号只到 2 级；只有"泛提醒"类（客服/刷单/公检法身份）单独出现时给 1 级。
    """
    hits = list(hits)
    if not hits:
        return 0
    if any(h.strong for h in hits):
        return 3
    if len(hits) >= 2:
        return 3
    if sum(len(h.matched) for h in hits) >= 4:
        return 3
    return 2 if hits[0].rule_id not in ("gjf_identity", "cs_refund", "sd_task", "boss_identity", "act_bank") else 1


def analyze(text: str) -> dict:
    """给 PetListener / 前端用的一份结论。

    返回 `{scam_level, scam_rule, reasons, hits}`；`scam_rule` 取排序后的第一条名字，
    多类别时用"、"连接前两条（message 里也只放这个短名）。
    """
    hits = match(text)
    lvl = level_of(hits)
    names = [h.name for h in hits[:2]]
    reasons = []
    for h in hits[:3]:
        reasons.append(f"{h.name}（命中 {len(h.matched)} 处：{'/'.join(h.matched[:3])}）")
    return {
        "scam_level": lvl,
        "scam_rule": "、".join(names),
        "reasons": reasons,
        "hits": [h.to_dict() for h in hits],
    }


def dumps(text: str) -> str:
    return json.dumps(analyze(text), ensure_ascii=False)
