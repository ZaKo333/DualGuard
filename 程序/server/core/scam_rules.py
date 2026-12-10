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
import sys
from dataclasses import dataclass, field
from pathlib import Path

try:  # 允许在没有 pyyaml 的环境里退化（只用内置空表，不阻塞启动）
    import yaml
except Exception:  # noqa: BLE001
    yaml = None  # type: ignore[assignment]


_warned_missing: set[str] = set()


def _warn_missing(path: Path) -> None:
    """规则库文件不存在时喊一声（每个路径只喊一次）。

    2026-12-09 20:50 加：以前这里静默返回空表，冻结版把 configs 落到 `_internal` 下找不到，
    表现就是「诈骗话术一条都不报」，而且日志里一个字都没有。
    """
    key = str(path)
    if key in _warned_missing:
        return
    _warned_missing.add(key)
    print(f"[scam] 规则库缺失，判级将永远为空：{path}", flush=True)

def _project_root() -> Path:
    """frozen（PyInstaller onedir）时按 exe 所在目录找 configs，与 `server/api/main.py` 同一套写法。

    2026-12-09 20:45 修（3号 报）：冻结后 `__file__` 是 `<_MEIPASS>/server/core/scam_rules.pyc`，
    `parents[2]` 落到 `_internal`，于是去 `_internal/configs/scam_rules.yaml` 找 —— 那个文件不存在，
    规则库静默变成 0 条（连日志都不打）。源码模式下行为完全不变。
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


PROJECT_ROOT = _project_root()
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
    # 2号 2026-12-07 23:05 拍板（Q1）：强信号 + 组合门。
    # `strong=True` 时，光命中关键词还不够，必须 `strong_requires` 里的要素
    # **至少命中 2 个**才算强信号（单条规则即可升 danger）。
    # 动机：「我是市公安局的，你的身份证被冒用涉嫌洗钱」该报红，而「我没涉嫌任何事」
    # 这种正常辩解不能报红——两者都含"涉嫌/洗钱"这类词，区别在"有没有同时自称身份 + 要动钱"。
    strong: bool = False
    strong_requires: tuple[str, ...] = ()


@dataclass
class RuleHit:
    rule_id: str
    name: str
    matched: list[str] = field(default_factory=list)
    combo_ok: bool = False
    strong_ok: bool = False        # 强信号（要素 ≥2）成立
    elements: list[str] = field(default_factory=list)   # 命中的要素名，诊断用
    # 这条规则**本身**是不是强信号（配置里 `strong: true`）。
    # 和 strong_ok 是两件事：strong 说的是规则的属性，strong_ok 说的是这次够不够要素。
    # 上层要靠它决定"要不要给 60 秒累积留锚点"。
    strong: bool = False

    def to_dict(self) -> dict:
        return {
            "rule_id": self.rule_id,
            "name": self.name,
            "matched": list(self.matched),
            "combo_ok": self.combo_ok,
            "strong_ok": self.strong_ok,
            "elements": list(self.elements),
            "strong": self.strong,
        }


_cache: dict[str, object] = {"mtime": None, "rules": [], "elements": {}}


def load_rules(path: Path | str | None = None, *, force: bool = False) -> list[Rule]:
    """读 YAML 规则库；文件 mtime 变了自动重载（热改词表不用重启）。"""
    p = Path(path) if path else RULES_PATH
    try:
        mtime = p.stat().st_mtime
    except OSError:
        _cache.update({"mtime": None, "rules": [], "elements": {}})
        _warn_missing(RULES_PATH)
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
    # 要素表：{要素名: (词, 词, …)}。缺这一段时 strong 规则退化成"直接算强信号"，
    # 那样会把「我没涉嫌任何事」判红——所以宁可让它不生效，也不静默放宽。
    elements: dict[str, tuple[str, ...]] = {}
    for name, words in (data.get("elements") or {}).items():
        try:
            elements[str(name)] = tuple(str(w) for w in (words or []) if str(w))
        except TypeError:
            print(f"[scam] 要素 {name} 格式不对，已跳过", flush=True)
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
                    strong=bool(item.get("strong")),
                    strong_requires=tuple(str(x) for x in (item.get("strong_requires") or [])),
                )
            )
        except (KeyError, TypeError, ValueError) as exc:
            print(f"[scam] 跳过一条坏规则：{exc}", flush=True)
    _cache.update({"mtime": mtime, "rules": rules, "elements": elements})
    return rules


def load_elements(path: Path | str | None = None) -> dict[str, tuple[str, ...]]:
    """要素表（强信号组合门用）。跟着 load_rules 的缓存一起刷新。"""
    load_rules(path)
    return dict(_cache.get("elements") or {})   # type: ignore[arg-type]


def _norm(text: str) -> str:
    """去空白与句读，让"安全 账户"也能命中；不做同音/近义替换（误报成本太高）。"""
    return re.sub(r"[\s，。、！？；：,.!?;:~～…—\-（）()「」『』“”\"'']+", "", text or "")


def norm(text: str) -> str:
    """公开版 `_norm`（2号 2026-12-09 19:05 要的：判级器不该调私有函数）。

    `_norm` 保留为别名，老调用点不用改。
    """
    return _norm(text)


def rule_by_id(rid: str, rules: list[Rule] | None = None) -> Rule | None:
    """按规则号取 `Rule`；取不到返回 None（不抛）。"""
    if not rid:
        return None
    for r in rules if rules is not None else load_rules():
        if r.rule_id == rid:
            return r
    return None


def rule_words(rule: Rule | None, elems: dict[str, tuple[str, ...]] | None = None) -> list[str]:
    """一条规则的全部"信号词"：关键词 + 高危组合的两端 + 两端的要素同义词。

    判级器只要一条规则里的**任意一个信号词**出现在当前句，就说明这一句确实参与了
    那条结论（而不是上一句的结论往后串味）。去重、保持原顺序、丢掉空串。
    """
    if rule is None:
        return []
    if elems is None:
        try:
            elems = load_elements()
        except Exception:                       # noqa: BLE001
            elems = {}
    out: list[str] = []
    for w in list(rule.keywords):
        out.append(str(w))
    for a, b in rule.combos:
        for side in (a, b):
            out.append(str(side))
            out.extend(str(x) for x in (elems.get(str(side)) or ()))
    seen: set[str] = set()
    uniq = [w for w in out if w and not (w in seen or seen.add(w))]
    return uniq


def rule_in_text(rid: str, text: str) -> bool:
    """规则 `rid` 的信号词是否出现在 `text` 里（判"这一句有没有参与那条结论"）。

    规则不存在、文本为空、词典加载失败一律返回 False —— 判级器拿它当"没贡献"处理，
    宁可退化成单句判级，也不要把上一句的结论往后串。
    """
    try:
        rule = rule_by_id(rid)
        if rule is None:
            return False
        cur = _norm(text or "")
        if not cur:
            return False
        return any(w in cur for w in rule_words(rule))
    except Exception:                           # noqa: BLE001
        return False



def match(text: str, rules: list[Rule] | None = None) -> list[RuleHit]:
    """返回命中的规则（高危组合/强信号成立的排前面）。"""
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
    elems = load_elements()
    present = {name for name, words in elems.items() if any(w in norm for w in words)}
    hits: list[RuleHit] = []
    for rule in rules if rules is not None else load_rules():
        matched = [kw for kw in rule.keywords if kw and kw in norm]
        if not matched:
            continue
        combo_ok = any(a in norm and b in norm for a, b in rule.combos)
        # 强信号：要求 strong_requires 里**至少 2 个要素**同时出现。
        # 要素表缺失（或规则没配 strong_requires）时 strong_ok 恒 False —— 宁可退回
        # "单条只到 warn"，也不要因为没有要素表就把所有含词的正常辩解判红。
        strong_ok = bool(
            rule.strong
            and len(rule.strong_requires) >= 2
            and len(present & set(rule.strong_requires)) >= 2
        )
        hits.append(RuleHit(rule.rule_id, rule.name, matched, combo_ok,
                            strong_ok, sorted(present & set(rule.strong_requires)),
                            bool(rule.strong)))
    hits.sort(key=lambda h: (h.combo_ok, h.strong_ok, len(h.matched)), reverse=True)
    return hits


def level_name(hits: list[RuleHit]) -> str:
    if not hits:
        return "none"
    if (any(h.combo_ok for h in hits) or any(h.strong_ok for h in hits)
            or len({h.rule_id for h in hits}) >= 2):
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
        + (f"[强信号要素：{'/'.join(h.elements)}]" if h.strong_ok else "")
        for h in hits[:3]
    ]
    return {
        "scam_level": lvl,
        "scam_rule": hits[0].rule_id if hits else "",
        "scam_name": hits[0].name if hits else "",
        "scam_hits": hits[0].matched if hits else [],
        "scam_rules": [h.rule_id for h in hits],
        "strong_rule": next((h.rule_id for h in hits if h.strong_ok), ""),
        "reasons": reasons,
        "hits": [h.to_dict() for h in hits],
    }


def dumps(text: str) -> str:
    return json.dumps(analyze(text), ensure_ascii=False)
