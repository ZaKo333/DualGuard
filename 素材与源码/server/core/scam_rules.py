"""诈骗话术规则层（桌宠 P3 的第一层）。

规则库是**数据文件** `configs/scam_rules.yaml`（2号 2026-12-06 契约：改规则不该动代码）。
本模块只负责：加载 → 匹配 → 定级 → 输出一份前端能直接用的 dict。

判级（严格按 2号 的契约）：

    none   没命中任何规则
    warn   命中 1 条，且没有满足高危组合
    danger 任一规则的高危组合成立，或命中 ≥2 条不同规则

设计原则（宁少勿多）：

1. **只说"话术像什么"，不说"这人是骗子"**。缺省文案永远带"疑似"。
2. **不做模糊匹配**。中文没有词边界，"立案"不能匹配"立法"；宁可漏也不误。
3. **单独的问候不算**：你好 / 在吗 / 方便吗 / 谢谢 —— "在吗"只在 R3 里配合借钱词才计数。
4. **规则库热加载**：`analyze()` 每次读文件 mtime，改了词表不用重启（桌宠是常驻进程）。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

try:  # 允许在没有 pyyaml 的环境里退化（只用内置空表，不阻塞启动）
    import yaml
except Exception:  # noqa: BLE001
    yaml = None  # type: ignore[assignment]

PROJECT_ROOT = Path(__file__).resolve().parents[2]
RULES_PATH = PROJECT_ROOT / "configs" / "scam_rules.yaml"

#: 2号 契约里的三档；数值档位保留给内部排序用（warn=2, danger=3）
LEVEL_NAMES = ("none", "warn", "danger")
_LEVEL_TO_INT = {"none": 0, "warn": 2, "danger": 3}

#: 单独出现时不算证据的寒暄（"在吗" 例外：它在 R3 的关键词里，需要配合借钱词才定级）
_GREETING_ONLY = ("你好", "您好", "在吗", "方便吗", "谢谢", "喂")


@dataclass(frozen=True)
class Rule:
    rule_id: str
    name: str
    keywords: tuple[str, ...] = ()
    combos: tuple[tuple[str, str], ...] = ()
    note: str = ""


@dataclass
class RuleHit:
    rule_id: str
    name: str
    matched: list[str] = field(default_factory=list)
    combo_ok: bool = False

    def to_dict(self) -> dict:
        return {
            "rule_id": self.rule_id,
            "name": self.name,
            "matched": list(self.matched),
            "combo_ok": self.combo_ok,
        }


_cache: dict[str, object] = {"mtime": None, "rules": []}


def load_rules(path: Path | str | None = None, *, force: bool = False) -> list[Rule]:
    """读 YAML 规则库；文件 mtime 变了自动重载（热改词表不用重启）。"""
    p = Path(path) if path else RULES_PATH
    try:
        mtime = p.stat().st_mtime
    except OSError:
        _cache.update({"mtime": None, "rules": []})
        return []
    if not force and _cache["mtime"] == mtime:
        return _cache["rules"]  # type: ignore[return-value]
    if yaml is None:
        return []
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except Exception as exc:  # noqa: BLE001
        print(f"[scam] 规则库读取失败（{exc}），本轮按无规则处理", flush=True)
        return []
    rules: list[Rule] = []
    for item in data.get("rules") or []:
        try:
            rules.append(
                Rule(
                    rule_id=str(item["id"]),
                    name=str(item["name"]),
                    keywords=tuple(str(k) for k in (item.get("keywords") or [])),
                    combos=tuple((str(a), str(b)) for a, b in (item.get("combos") or [])),
                    note=str(item.get("note") or ""),
                )
            )
        except (KeyError, TypeError, ValueError) as exc:
            print(f"[scam] 跳过一条坏规则：{exc}", flush=True)
    _cache.update({"mtime": mtime, "rules": rules})
    return rules


def _norm(text: str) -> str:
    """去空白与句读，让"安全 账户"也能命中；不做同音/近义替换（误报成本太高）。"""
    return re.sub(r"[\s，。、！？；：,.!?;:~～…—\-（）()「」『』“”\"'']+", "", text or "")


def match(text: str, rules: list[Rule] | None = None) -> list[RuleHit]:
    """返回命中的规则（高危组合成立的排前面）。"""
    norm = _norm(text)
    if not norm:
        return []
    # 整句只是寒暄 → 一律不算（把寒暄词抠掉，剩下的不足 3 字视为没信息量）。
    # 注意别写成 `all(...)`：空列表的 all() 是 True，会把"安全账户转账"这种 6 字真命中吃掉。
    rest = norm
    for g in _GREETING_ONLY:
        rest = rest.replace(g, "")
    if len(rest) <= 2:
        return []
    hits: list[RuleHit] = []
    for rule in rules if rules is not None else load_rules():
        matched = [kw for kw in rule.keywords if kw and kw in norm]
        if not matched:
            continue
        combo_ok = any(a in norm and b in norm for a, b in rule.combos)
        hits.append(RuleHit(rule.rule_id, rule.name, matched, combo_ok))
    hits.sort(key=lambda h: (h.combo_ok, len(h.matched)), reverse=True)
    return hits


def level_name(hits: list[RuleHit]) -> str:
    if not hits:
        return "none"
    if any(h.combo_ok for h in hits) or len({h.rule_id for h in hits}) >= 2:
        return "danger"
    return "warn"


def level_of(hits: list[RuleHit]) -> int:
    """内部数值档位（none=0 / warn=2 / danger=3），给旧调用方与排序用。"""
    return _LEVEL_TO_INT[level_name(hits)]


def analyze(text: str) -> dict:
    """给 PetListener / 前端用的一份结论。

    返回字段（除 `reasons`/`hits` 是给人看的，其余都进 evidence）：
        scam_level   none | warn | danger
        scam_rule    命中的第一个规则 id（如 "R2"），未命中为空串
        scam_name    该规则的人话短名（如 "冒充客服"）
        scam_hits    命中的关键词列表
        scam_rules   命中的所有规则 id
    """
    hits = match(text)
    lvl = level_name(hits)
    reasons = [
        f"{h.rule_id} {h.name}（命中 {len(h.matched)} 处：{'/'.join(h.matched[:4])}"
        + ("，高危组合成立）" if h.combo_ok else "）")
        for h in hits[:3]
    ]
    return {
        "scam_level": lvl,
        "scam_rule": hits[0].rule_id if hits else "",
        "scam_name": hits[0].name if hits else "",
        "scam_hits": hits[0].matched if hits else [],
        "scam_rules": [h.rule_id for h in hits],
        "reasons": reasons,
        "hits": [h.to_dict() for h in hits],
    }


def dumps(text: str) -> str:
    return json.dumps(analyze(text), ensure_ascii=False)
