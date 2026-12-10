"""诈骗话术·语义层（桌宠 P3 第二层）。

第一层 `scam_rules.py` 靠关键词，换词就漏（"把资金转入监管账户"没有"安全账户"三个字）。
这一层不认名词，只认**施压结构**：制造时限 / 要求保密 / 冒充权威 / 指挥操作 / 后果恐吓 /
情绪勒索——无论话术包装成什么案子，这六件事的组合形态是稳定的。

判级（`semantic_level`）：

    none    命中 0~1 组
    warn    命中 2 组
    danger  命中 >=3 组，或命中 yaml 里 combos 的"结构性组合"（如 限时+后果）

**但它单独最多只当 warn 用**（见 `combine()`）：语义特征在正常对话里也出现
（"我现在就要出门了"就有时限压迫），单靠它定罪会误报。

设计原则：
1. 规则库是数据文件 `configs/scam_semantic.yaml`，改词表不动代码（同第一层）。
2. 子串匹配、去空白句读，不做同音/近义（误报成本高于漏报）。
3. 热加载：每次 `analyze()` 看 mtime，桌宠是常驻进程，改完不用重启。
"""
from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

try:  # 与 scam_rules 一致：没有 pyyaml 时退化成空表，不阻塞启动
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
SEMANTIC_PATH = PROJECT_ROOT / "configs" / "scam_semantic.yaml"

LEVELS = ("none", "warn", "danger")
_LEVEL_TO_INT = {"none": 0, "warn": 2, "danger": 3}

_PUNCT = re.compile(r"[\s，。！？、,.!?；;：:…—\-~～\"'“”‘’（）()\[\]【】「」『』〈〉《》]+")


def _norm(text: str) -> str:
    return _PUNCT.sub("", text or "")


@dataclass(frozen=True)
class Group:
    group_id: str
    name: str
    patterns: tuple[str, ...] = ()


@dataclass
class GroupHit:
    group_id: str
    name: str
    matched: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"group_id": self.group_id, "name": self.name, "matched": list(self.matched)}


_cache: dict[str, object] = {"mtime": None, "groups": [], "combos": []}


def load_library(path: Path | str | None = None, *, force: bool = False) -> tuple[list[Group], list[tuple[str, str]]]:
    """返回 (组, 结构性组合)。文件 mtime 变了自动重载。"""
    p = Path(path) if path else SEMANTIC_PATH
    try:
        mtime = p.stat().st_mtime
    except OSError:
        _cache.update({"mtime": None, "groups": [], "combos": []})
        _warn_missing(SEMANTIC_PATH)
        return [], []
    if not force and _cache["mtime"] == mtime:
        return _cache["groups"], _cache["combos"]  # type: ignore[return-value]
    if yaml is None:
        return [], []
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except Exception as exc:  # noqa: BLE001
        print(f"[semantic] 语义库读取失败（{exc}），本轮按空处理", flush=True)
        return [], []
    groups: list[Group] = []
    for item in data.get("groups") or []:
        try:
            groups.append(Group(
                group_id=str(item["id"]),
                name=str(item["name"]),
                patterns=tuple(str(x) for x in (item.get("patterns") or [])),
            ))
        except (KeyError, TypeError, ValueError) as exc:
            print(f"[semantic] 跳过一组坏配置：{exc}", flush=True)
    combos: list[tuple[str, str]] = []
    for pair in data.get("combos") or []:
        try:
            a, b = pair
            combos.append((str(a), str(b)))
        except (TypeError, ValueError):
            continue
    _cache.update({"mtime": mtime, "groups": groups, "combos": combos})
    return groups, combos


def match(text: str, groups: list[Group] | None = None) -> list[GroupHit]:
    """返回命中的施压组（按命中词数降序）。"""
    norm = _norm(text)
    if len(norm) < 4:                      # 太短的话不判语义（"好"、"嗯"）
        return []
    use = groups if groups is not None else load_library()[0]
    hits: list[GroupHit] = []
    for g in use:
        matched = [p for p in g.patterns if p and p in norm]
        if matched:
            hits.append(GroupHit(g.group_id, g.name, matched))
    hits.sort(key=lambda h: len(h.matched), reverse=True)
    return hits


def level_name(hits: list[GroupHit], combos: list[tuple[str, str]] | None = None) -> str:
    if not hits:
        return "none"
    ids = {h.group_id for h in hits}
    for a, b in (combos if combos is not None else load_library()[1]):
        if a in ids and b in ids:
            return "danger"
    if len(ids) >= 3:
        return "danger"
    if len(ids) == 2:
        return "warn"
    return "none"


def level_of(hits: list[GroupHit], combos: list[tuple[str, str]] | None = None) -> int:
    return _LEVEL_TO_INT[level_name(hits, combos)]


def analyze(text: str) -> dict:
    """给 PetListener / 前端的一份结论。

    `semantic_level` 是**语义层自己的看法**；要变成对外结论必须过 `combine()`。
    """
    groups, combos = load_library()
    hits = match(text, groups)
    lvl = level_name(hits, combos)
    combo_ids = sorted({f"{a}+{b}" for a, b in combos if {a, b} <= {h.group_id for h in hits}})
    return {
        "semantic_level": lvl,
        "semantic_groups": [h.group_id for h in hits],
        "semantic_features": [h.name for h in hits],
        "semantic_combo": combo_ids,
        "semantic_reasons": [f"{h.group_id} {h.name}（{'/'.join(h.matched[:3])}）" for h in hits],
        "semantic_hits": [h.to_dict() for h in hits],
    }


def combine(rule_level: str, semantic_level: str, llm_level: str = "none") -> tuple[str, list[str]]:
    """三层合成**唯一**的判级入口（测试只测这里，免得三处各写一套规则）。

    约束（宁可少报）：
      * 规则层 danger  → danger（第一层本来就是强证据）
      * 规则 warn + 语义 warn/danger → danger（两个独立信号叠加）
      * 规则 none + 语义 danger → **warn**（语义单独不定罪）
      * 其余情况看 LLM：LLM danger 只有在"另有弱信号"时才升 danger，否则 → warn
      * 都弱 → 取最强者

    返回 (level, 依据列表)。
    """
    r = rule_level if rule_level in _LEVEL_TO_INT else "none"
    s = semantic_level if semantic_level in _LEVEL_TO_INT else "none"
    l = llm_level if llm_level in _LEVEL_TO_INT else "none"
    why: list[str] = []

    if r == "danger":
        return "danger", ["rule:danger"]
    if r == "warn" and s in ("warn", "danger"):
        why = ["rule:warn", f"semantic:{s}"]
        return "danger", why
    if r == "none" and s == "danger":
        return "warn", ["semantic:danger(单独不定罪)"]
    if l == "danger" and (r == "warn" or s in ("warn", "danger")):
        return "danger", [f"rule:{r}", f"semantic:{s}", "llm:danger"]
    if l == "danger":
        return "warn", ["llm:danger(单独不定罪)"]
    if r == "warn":
        return "warn", ["rule:warn"]
    if s == "warn":
        return "warn", ["semantic:warn"]
    if l == "warn":
        return "warn", ["llm:warn"]
    return "none", []
