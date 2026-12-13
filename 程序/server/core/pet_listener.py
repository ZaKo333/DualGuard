"""桌宠 P2：把「说完一句话」接到音频鉴真链路上。

链路：`MicVad` 切出一句 → SenseVoice 转写 → 喂给 `AudioRechecker` → 拿到分数 →
按六态契约产出一份 JSON（`status / message / message_level / evidence / ts`）。

三条边界，都是踩过或算过的：

1. **tropa 是 4.04s 定长窗**（64600 样本）。短句喂不满时模型只会补零，分不可信，
   所以 `AudioRechecker` 自己攒缓冲、`maybe_start()` 不满 **3.4s** 不触发——这里不另造逻辑，
   只负责把句子喂进去。

   > 与 2号 契约的**已知偏离**（2026-12-06 主人拍板"按 1号 的来"）：2号 要求"切句时若缓冲
   > ≥2.5s 就直接送、尾部补静音到 4.04s"，以缩短延迟。本实现保留 3.4s 门槛，理由是
   > 2.5s 语音 + 1.5s 补零会改变 tropa 的输入分布（它是在 4.04s 满窗上标定的），
   > 分数会偏；而对桌宠来说"判错"比"慢 1 秒"贵得多。等拿到标注数据再决定是否放开。
2. **重复文本要丢**：同一句被 VAD 切碎成两段、或用户复述时，3 秒内同名文本不再产事件
   （音频照喂，因为复核窗口靠的是声音不是文本）。
3. **回落时间由后端定**（2号 的形态契约）：alert 保持 6s，之后自动回 listening；
   `thinking` 超 8s 没结论就回 listening 并给"没结论"。前端不自己数秒。

不在这里做的事：诈骗规则（P3）、麦克风采集本身（在 `mic_vad`）、ASR 模型（在 `asr_sensevoice`）。
"""

from __future__ import annotations

import difflib
import re
import statistics
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable

# 六态。**不扩充**——这是与前端约好的契约。
STATUSES = ("idle", "listening", "thinking", "alert", "educate", "error")

# 人话上限（契约：≤24 字，前端按两行排版）
MESSAGE_MAX = 24

_PUNCT = re.compile(r"[\s，。！？、,.!?；;：:…—\-~～\"'“”‘’（）()\[\]【】「」『』〈〉《》]+")


def _combine_cached(current_level: str, llm_level: str) -> tuple[str, list[str]]:
    """poll() 里补 LLM 结论：它只能**升**、且单独最多到 warn。

    与 `scam_semantic.combine()` 同一条原则（单一弱层不定罪），但入口不同——
    这里拿的是"当前已经合成的结论"，而不是规则/语义各自的原始档位。
    """
    if llm_level not in ("warn", "danger"):
        return "none", []
    if current_level in ("warn", "danger"):
        lvl = "danger" if llm_level == "danger" else "warn"
        return lvl, [f"current:{current_level}", f"llm:{llm_level}"]
    return "warn", ["llm:danger(单独不定罪)" if llm_level == "danger" else "llm:warn"]


def normalize_text(text: str) -> str:
    """去标点空白后再比对，避免"你好。"与"你好"被当成两句不同的话。"""
    return _PUNCT.sub("", (text or "").strip())


@dataclass
class PetEvent:
    """给前端的那份 JSON。字段名与 2号 的形态契约一致。"""

    status: str
    message: str
    message_level: str                    # info | warn | danger
    evidence: dict[str, Any] = field(default_factory=dict)
    ts: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        msg = self.message if len(self.message) <= MESSAGE_MAX else self.message[: MESSAGE_MAX - 1] + "…"
        return {
            "status": self.status,
            "message": msg,
            "message_level": self.message_level,
            "evidence": dict(self.evidence),
            "ts": round(self.ts, 3),
        }


class PetListener:
    """一句话进、一份事件出。线程安全性：只在采集线程里调用 `note_utterance`。"""

    def __init__(self, rechecker: Any = None, *, dedup_s: float = 3.0,
                 alert_keep_s: float = 10.0, thinking_timeout_s: float = 8.0,
                 ai_threshold: float = 0.80, on_event: Callable[[PetEvent], None] | None = None,
                 llm: Any = None, use_semantic: bool = True,
                 prefilter: bool = False, recheck_window_s: float = 60.0,
                 error_after_failures: int = 3, dedup_ratio: float = 0.85,
                 error_after_5xx: int = 3, error_after_timeout: int = 5,
                 accumulate_window_s: float = 60.0,
                 meeting_only: bool = False,
                 direct: bool = False, danger_p: float = 0.95,
                 danger_pair_p: float = 0.85, bubble_dedup_s: float = 3.0,
                 bubble_window_s: float = 30.0, bubble_max: int = 2) -> None:
        self.rechecker = rechecker
        # 会议门控：True 时只有在会议里才处理（不在会议连判级都不做）。
        # "不跑 ASR"由采集侧负责（tools/mic_cue.py）；这里是第二道闸，
        # 防止别处误把 utterance 喂进来时白跑规则/语义/送检。
        self.meeting_only = bool(meeting_only)
        # 2026-12-09 18:55（2号）：规则只吃当前一句会漏报 —— VAD 常把
        # "…需要你配合退款，把卡号报一下"切成两句，要害词落在前半句。
        # 这里留最近几句，判级时拼成滚动窗口（≤15 秒、≤200 字）。
        self._recent_utts: list[tuple[str, float]] = []
        self.window_s = 15.0
        self.window_chars = 200
        self._last_window = ""
        self._meeting_active: Callable[[], bool] | None = None
        self.dedup_s = float(dedup_s)
        # 「同文本」的判定阈值：0.85 ≈ 允许一两个字不同（ASR 断句/语气词），
        # 但"你的账户涉嫌洗钱"和"请转到安全账户"这种完全不同的句子不会被吞。
        self.dedup_ratio = float(dedup_ratio)
        self.alert_keep_s = float(alert_keep_s)
        self.thinking_timeout_s = float(thinking_timeout_s)
        self.ai_threshold = float(ai_threshold)
        # ---- A 路径（单句直判）的判级与气泡节奏（12-13，2号 21:45 定案 3）----
        # 周期聚合会把抖动平均掉，单句直判不会：所以 warn 用 ai_threshold（0.80），
        # danger 要更硬的证据（0.95 一票，或连续两句 ≥0.85）。
        self.direct = bool(direct)
        self.danger_p = float(danger_p)
        self.danger_pair_p = float(danger_pair_p)
        # 气泡去重去的是**气泡**，不是球的状态（4号 的验收点）：连续两句都命中时
        # 第一句弹，第二句不弹，但球保持 danger、危险窗口按第二句续期。
        self.bubble_dedup_s = float(bubble_dedup_s)
        self.bubble_window_s = float(bubble_window_s)
        self.bubble_max = max(1, int(bubble_max))
        self._bubbles: deque[float] = deque(maxlen=16)   # 最近弹过气泡的时刻
        self._audio_hits: deque[tuple[float, float]] = deque(maxlen=8)  # (ts, p) 直判命中
        self._bubble_suppressed: int = 0
        self._feed_without_text: int = 0    # B 修复的可见面：ASR 空还照样喂了几次
        # 2号 21:45 定案 P2-②：连续这么多次拿不到结论才报 error（thinking 期间保持 thinking）
        # 2号 2026-12-07 23:05 修订（Q3-②）：**分开计数，不混算**——
        #   5xx（上游真挂了）连续 3 次 → error
        #   timeout（多是网络抖动）连续 5 次 → error
        # 任一路成功即全部清零。`error_after_failures` 保留给"没有任何 latest 的超时"
        # 那条老路径，默认等于 timeout 阈值。
        self.error_after_5xx = max(1, int(error_after_5xx))
        self.error_after_timeout = max(1, int(error_after_timeout))
        self.error_after_failures = max(1, int(error_after_failures))
        self.on_event = on_event
        self.llm = llm                 # ScamLlmAsync；None 或不可用 = 第三层不参与
        self.use_semantic = bool(use_semantic)
        # 「危险词先行」：产品定义是"先看桌面上有没有危险词，出现了才打开鉴真模型"。
        # 默认 False 保持旧行为（每句都送复核），产品路径传 True：
        # 只有命中危险词那一刻才开一个窗口（默认 60 秒），窗口内每句都送，
        # 因为"这句话是真人说的还是合成的"要听完一整段才有意义。
        self.prefilter = bool(prefilter)
        self.recheck_window_s = float(recheck_window_s)
        # R1 的 60 秒累积兜底（2026-12-07 23:05）：强信号规则"要素不够"时留锚点，
        # 窗口内出现第二个信号（别的规则 / 语义层）就升 danger。
        # 真实话术是分句推进的：「我是市公安局的」→「你涉嫌洗钱」→「转到安全账户」，
        # 单看每句都不够三个要素，只看组合门永远抓不到。
        self.accumulate_window_s = float(accumulate_window_s)
        self._anchor_rule: str = ""
        self._anchor_ts: float = 0.0
        # 布锚点那一刻已经见过的要素。后面同一规则再命中、但带来**新要素**时，
        # 说明话术在往前推进（身份 → 案件 → 资金），这才是要抓的东西。
        self._anchor_elements: set[str] = set()
        if self.llm is not None:
            try:
                self.llm.start()
            except Exception:          # noqa: BLE001
                self.llm = None

        self._last_text: str = ""
        self._last_text_ts: float = 0.0
        self._last_level: str = "none"      # 上一句的判级（去重要"升级优先"）
        self._dedup_dropped: int = 0        # 被去重丢掉的句数（报告用）
        # 2号 Q3-①：不做同人判定（没有说话人分离），改成"只看最近 2 句、且间隔 < dedup_s"。
        # 两个人先后说同一句，中间必然超过 3 秒，这条窗口就够把他们分开。
        self._recent: deque[tuple[str, float]] = deque(maxlen=2)
        self._streak_5xx: int = 0           # 连续 5xx 次数
        self._streak_timeout: int = 0       # 连续超时次数
        self._no_result_streak: int = 0     # 兼容字段：两路之和（报告/快照用）
        self._raw: list[str] = []          # 最近识别到的几句原话（报告/调试用）
        self._scam: dict[str, Any] = {}    # 第一层（规则）的原始结论
        self._semantic: dict[str, Any] = {}  # 第二层（语义）的原始结论
        self._level: str = "none"          # 三层合成后的对外结论
        self._level_why: list[str] = []
        self._llm_level: str = "none"
        self._llm_reason: str = ""
        self._thinking_since: float = 0.0
        self._alert_until: float = 0.0
        self._round_seen: int = 0
        self._last_event: PetEvent | None = None
        self._rounds: int = 0
        self._recheck_until: float = 0.0   # 危险词触发后的鉴真窗口（prefilter 模式用）
        self._judge_cache: tuple[str, dict, dict, str, list] | None = None
        self._feed: dict[str, Any] = {}    # 本句的送检留痕（fed / armed_before / in_window_s / trigger_rule）

    # ------------------------------------------------------------------ 输入
    # ---- 文本判级（规则 + 语义） -------------------------------------
    def _trigger_rule(self, judg: tuple[dict, dict, str, list[str]] | None) -> str:
        """这一句"为什么"打开鉴真：规则 id 优先，其次语义组。

        返回空串表示"没命中，只是恰好还在窗口里"——录屏时这两种要能分开，
        否则看不出"是这一句触发的"还是"还在上一句开的窗口里"。
        """
        if judg is None:
            return ""
        scam, semantic, level, _why = judg
        if level == "none":
            return ""
        rid = str(scam.get("scam_rule") or "")
        if rid:
            return rid
        combo = [str(x) for x in (semantic.get("semantic_combo") or [])]
        if combo:
            return "semantic:" + "+".join(combo)
        groups = [str(x) for x in (semantic.get("semantic_groups") or [])]
        if groups:
            return "semantic:" + ",".join(groups)
        return "semantic:unknown"

    def _accumulate(self, rule_id: str, lvl: str, now: float) -> dict:
        """R1 的 60 秒累积兜底。返回 {}（没发生）或 {upgraded, anchor_rule, anchor_age_s, second}。

        两个动作，顺序不能反：
          1) **先判**当前这句能不能借锚点升级（此时锚点必须是"之前留下的"，
             不能是这句刚建的——否则「我是市公安局的」自己就把自己升成 danger）；
          2) **再布/续**锚点：强信号规则命中但要素不够时记下来。

        "第二个信号"必须与锚点**不同源**：别的规则命中，或语义层命中。
        同一条 R1 反复说（还是只有身份）不算——那只是一个人重复自我介绍。
        """
        win = max(1.0, self.accumulate_window_s)
        alive = bool(self._anchor_rule) and (now - self._anchor_ts) <= win
        hits = list(self._scam.get("hits") or [])

        second = ""
        if alive:
            for h in hits:
                rid = str(h.get("rule_id") or "")
                if rid and rid != self._anchor_rule:
                    second = rid
                    break
            if not second:
                # 同一句强信号规则**要素变多**也算第二个信号。
                # 这是真实话术的形态：「我是市公安局的」（身份）→「你涉嫌洗钱」（案件），
                # 两句都只命中 R1，但要素在往前推。只看"规则 id 不同"会漏掉这种推进。
                for h in hits:
                    if str(h.get("rule_id") or "") != self._anchor_rule:
                        continue
                    cur = set(str(x) for x in (h.get("elements") or []))
                    grew = cur - self._anchor_elements
                    if grew:
                        second = f"{self._anchor_rule}:" + "+".join(sorted(grew))
                    break
            if not second:
                sem_lvl = str(self._semantic.get("semantic_level") or "none")
                if sem_lvl in ("warn", "danger"):
                    feats = [str(x) for x in (self._semantic.get("semantic_combo")
                                              or self._semantic.get("semantic_groups")
                                              or [])]
                    second = "semantic:" + ("+".join(feats[:2]) if feats else "hit")

        out: dict = {}
        if alive and second and lvl != "danger":
            out = {
                "upgraded": True,
                "anchor_rule": self._anchor_rule,
                "anchor_age_s": round(now - self._anchor_ts, 1),
                "second": second,
            }

        # 布/续锚点。同一规则重复命中**不刷新时间戳**——窗口应该从第一次说起算，
        # 否则一个人慢慢说上五分钟，锚点会被无限续命。
        for h in hits:
            if h.get("strong") and not h.get("strong_ok"):
                rid = str(h.get("rule_id") or "")
                if not alive or rid != self._anchor_rule:
                    self._anchor_rule, self._anchor_ts = rid, now
                    self._anchor_elements = set(str(x) for x in (h.get("elements") or []))
                break
        return out

    def _window_text(self, raw: str, now: float) -> str:
        """把最近几句拼成判级用的滚动窗口：新句在前，逐句往前加，超时或超长就停。

        2026-12-09 19:45（1号 报的 bug）：窗口边界必须用**调用方给的 now**，
        不能用墙钟 —— 否则离线回放/假时钟复跑时，窗口永远是"刚说过"，
        「30 秒前那句该过期」这条根本验不出来。
        """
        raw = (raw or "").strip()
        parts = [raw] if raw else []
        total = len(raw)
        for text, ts in reversed(self._recent_utts):
            if now - ts > self.window_s:
                break
            t = (text or "").strip()
            if not t or t == raw:
                continue
            if total + len(t) > self.window_chars:
                break
            parts.append(t)
            total += len(t)
        win = "".join(parts)
        # 新句入窗，供下一句用；只留窗口期内的
        self._recent_utts.append((raw, now))
        self._recent_utts = [(t, ts) for t, ts in self._recent_utts
                             if now - ts <= self.window_s][-6:]
        return win

    def _judge(self, raw: str, win: str = "") -> tuple[dict, dict, str, list[str]]:
        """一次判级，返回 (规则结论, 语义结论, 合成级, 依据)。

        prefilter 模式下要在"喂音频之前"就知道危险词有没有命中，
        所以把它抽成单独方法，并用 `_judge_cached` 避免同一句算两遍。
        """
        try:
            from . import scam_rules as _sr
            from . import scam_semantic as _ss

            # 2026-12-09 19:00（2号）：先按"当前这一句"判，语义与基线都不变；
            # 只有当前句自己判不出结论时，才用滚动窗口补一刀 ——
            # 且**只接受组合命中**（两个要素分处两句，例如"需要你配合退款" + "把卡号报一下"）。
            # 这样"危险词后面的普通句"不会被上一句带偏（tools\test_pet_prefilter.py 守着这条）。
            win = (win or "").strip() or raw.strip()
            self._last_window = win
            scam = _sr.analyze(raw)
            semantic = _ss.analyze(raw) if self.use_semantic else {
                "semantic_level": "none", "semantic_groups": [], "semantic_features": [],
                "semantic_combo": [], "semantic_reasons": [], "semantic_hits": [],
            }
            rule_lvl = str(scam.get("scam_level") or "none")
            sem_lvl = str(semantic.get("semantic_level") or "none")
            level, why = _ss.combine(rule_lvl, sem_lvl)
            if level == "none" and win and win != raw.strip():
                wscam = _sr.analyze(win)
                wlvl = str(wscam.get("scam_level") or "none")
                wcombo = [h for h in (wscam.get("hits") or [])
                          if isinstance(h, dict) and h.get("combo_ok")]
                # 窗口这一刀必须"当前句也参与了"：组合里的要素至少有一个出现在**这一句**里，
                # 否则就是上一句的结论在往后串味（tools\test_pet_listener.py 守着这条）。
                rid = str(wscam.get("scam_rule") or "")
                contrib = False
                if rid:
                    try:
                        rule = next((r for r in _sr.load_rules() if r.rule_id == rid), None)
                    except Exception:                            # noqa: BLE001
                        rule = None
                    if rule is not None:
                        cur = _sr._norm(raw or "")
                        words = list(rule.keywords)
                        try:
                            elems = _sr.load_elements()
                        except Exception:                        # noqa: BLE001
                            elems = {}
                        for a, b in rule.combos:
                            words.extend([str(a), str(b)])
                            words.extend(list(elems.get(str(a), ())))
                            words.extend(list(elems.get(str(b), ())))
                        contrib = any(w and str(w) in cur for w in words)
                if contrib and wlvl not in ("", "none"):
                    scam = dict(wscam)
                    scam["windowed"] = True
                    level = wlvl
                    why = list(wscam.get("reasons") or why)
        except Exception:                                        # noqa: BLE001
            scam = {"scam_level": "none", "scam_rule": "", "scam_name": "",
                    "reasons": [], "hits": []}
            semantic = {"semantic_level": "none", "semantic_features": [],
                        "semantic_reasons": [], "semantic_combo": []}
            level, why = "none", []
        return scam, semantic, level, list(why)

    def _judge_cached(self, raw: str, win: str = "") -> tuple[dict, dict, str, list[str]]:
        c = self._judge_cache
        if c is not None and c[0] == raw and c[5] == win:
            return c[1], c[2], c[3], c[4]
        res = self._judge(raw, win)
        self._judge_cache = (raw, res[0], res[1], res[2], res[3], win)
        return res

    def set_meeting_active(self, getter: Callable[[], bool] | None) -> None:
        """注入现在在不在会议里的判定函数（None = 不门控）。"""
        self._meeting_active = getter

    def _in_meeting(self) -> bool:
        if not self.meeting_only or self._meeting_active is None:
            return True
        try:
            return bool(self._meeting_active())
        except Exception:  # noqa: BLE001 判定失败按在会议里处理，宁可多跑不漏报
            return True

    def note_utterance(self, utterance: Any, text: str | None = None,
                       now: float | None = None) -> PetEvent | None:
        if not self._in_meeting():
            return None
        """VAD 切出一句后调用。`text` 为 None 时用 `utterance.text`（ASR 结果）。

        返回事件；重复文本返回 None（不产事件，但音频照喂）。
        """
        now = time.time() if now is None else now
        raw = (text if text is not None else getattr(utterance, "text", "") or "").strip()
        norm = normalize_text(raw)

        # 先判文本（毫秒级、纯本地），再决定要不要开鉴真。
        _win = self._window_text(raw, now) if norm else ""
        judg = self._judge_cached(raw, _win) if norm else None
        # 「为什么送检」要留痕：2号 20:40 要求每句带 trigger_rule + in_window_s，
        # 否则录屏只看得到"球变红了"，说不清是哪条规则触发的。
        trigger_rule = self._trigger_rule(judg)
        armed_before = now < self._recheck_until

        pcm = getattr(utterance, "pcm", None)
        pcm_ok = pcm is not None and bool(getattr(pcm, "size", 0))
        sent = False
        if self.direct:
            # ---- A 路径：不看 ASR、不看危险词窗口，一句说完就判这一句 ----
            # 入口不挂文本（B 修复）也不挂 prefilter：产品语义是"你说完一句，球就能给反应"。
            feed = bool(pcm_ok)
            if feed and self.rechecker is not None:
                try:
                    self.rechecker.feed(pcm.tobytes())
                    sent = bool(self.rechecker.feed_utterance(pcm.tobytes()))
                except Exception:  # noqa: BLE001 复核器坏了不能连累采集
                    sent = False
        else:
            if self.prefilter:
                # 产品定义：桌面上听到"危险词"才打开鉴真模型。
                # 命中那一刻开一个窗口，窗口内每句都送——音色判断要听完一段才有意义。
                if judg is not None and judg[2] != "none":
                    self._recheck_until = max(self._recheck_until, now + self.recheck_window_s)
                # B 修复（12-13）：这里原来还有 `and bool(norm)` —— ASR 一出空文本，
                # 音频轴就整条假死（日志里一声不响，只能靠"球一直不红"才发现）。
                # 文本只是"为什么送检"的解释，不是"能不能送检"的前提。
                feed = now < self._recheck_until
            else:
                feed = True          # 旧行为：每句都喂，复核器自己攒缓冲
            if feed and pcm_ok and self.rechecker is not None:
                try:
                    self.rechecker.feed(pcm.tobytes())
                    self.rechecker.maybe_start()
                except Exception:  # noqa: BLE001 复核器坏了不能连累采集
                    pass
            if feed and not norm:
                self._feed_without_text += 1
        self._feed = {
            "fed": bool(feed),
            "mode": "direct" if self.direct else "periodic",
            "sent": bool(sent),
            "armed_before": bool(armed_before),
            "in_window_s": round(max(0.0, self._recheck_until - now), 1),
            "trigger_rule": trigger_rule,
        }

        if not norm:
            if not pcm_ok:
                # 3号 的复核点：「没听清」应该只在**真的没声音**时出现。
                return self._emit(PetEvent("error", "没听清，再说一次？", "warn", {"text": ""}, now))
            # 有声音、ASR 失手：音频轴照跑，这句只报"正在判断"，不冒充识别失败。
            return self._emit(PetEvent(
                "thinking", "听到了，正在判断…", "info",
                {"text": "", "asr_empty": True, "buffered_s": self._buffered_s()}, now))

        # 去重（2号 21:45 定案 P2-①）：**同一段话连续重复**才丢，而且**升级优先**。
        # "同文本"按编辑距离算，不是逐字节相等——ASR 每次断句/加语气词会差一两个字，
        # 逐字节相等几乎不会命中，等于没去重（实测同一句连说三遍，三次都出事件）。
        # 升级优先：重复的那句如果判级更高就放行，否则"复述一遍并加上'安全账户'"
        # 会被当成重复吃掉，反而漏掉升级。
        _order = {"none": 0, "warn": 1, "danger": 2}
        new_lvl = judg[2] if judg else "none"
        # 2号 2026-12-07 23:05 修订（Q3-①）：去重窗口收窄到「最近 2 句内、且间隔 < dedup_s」。
        # 不做同人判定（没有说话人分离，硬做只能靠音色相似度，是给自己造坑）——
        # 两个人先后说同一句中间必然超过 3 秒，这条窗口就足以把他们分开。
        near_dup = False
        for old_norm, old_ts in reversed(self._recent):
            if (now - old_ts) > self.dedup_s:
                continue
            if old_norm == norm or difflib.SequenceMatcher(
                    None, norm, old_norm).ratio() >= self.dedup_ratio:
                near_dup = True
                break
        if near_dup and _order.get(new_lvl, 0) <= _order.get(self._last_level, 0):
            self._dedup_dropped += 1
            self._recent.append((norm, now))
            return None

        self._last_text, self._last_text_ts = norm, now
        self._last_level = new_lvl
        self._recent.append((norm, now))
        self._raw = (self._raw + [raw])[-8:]
        self._rounds += 1
        self._thinking_since = now

        # P3 三层：规则（关键词）→ 语义（施压结构）→ LLM（兜底，异步）。
        # 前两层都是毫秒级、都在本地；LLM 只在"前两层没到 danger"时才问一次。
        # 合成规则只在 scam_semantic.combine() 里写一份，避免三处各一套。
        scam, semantic, level, why = judg if judg is not None else self._judge(raw, _win)
        self._scam, self._semantic, self._level, self._level_why = scam, semantic, level, why

        lvl = self._level
        rule_id = str(self._scam.get("scam_rule") or "")
        rule_name = str(self._scam.get("scam_name") or "")
        # R1 的 60 秒累积兜底（2号 2026-12-07 23:05 建议里的另一半）。
        # 要素组合门解决的是"一句话里三要素齐不齐"，但真实话术是**分句推进**的：
        # 「我是市公安局的」（只有身份）→ 隔两句 →「你涉嫌洗钱」（只有案件）→
        # 「转到安全账户」。单看每句都只有 1~2 个要素，组合门永远开不了。
        # 所以再加一条时间窗：强信号规则**没够要素**时留一个锚点，60 秒内出现
        # 任何一个"第二个信号"（别的规则命中，或语义层命中），就升 danger。
        accum = self._accumulate(rule_id, lvl, now)
        if accum.get("upgraded"):
            lvl = "danger"
        scam_ev = {
            "text": raw,
            "scam_text": getattr(self, "_last_window", ""),
            "asr_text": raw,
            "scam_level": lvl,
            "scam_rule": rule_id,
            # 2026-12-09 19:05：5号 要的判据字段 —— 这条结论是不是"把前一句合进来"得出的。
            # 页面用它加一枚「跨句」chip，解释"这句看着无辜为什么也报了"。
            "windowed": bool(self._scam.get("windowed")),
            "scam_hits": self._scam.get("scam_hits", []),
            "scam_reasons": self._scam.get("reasons", []),
            "semantic_level": self._semantic.get("semantic_level", "none"),
            "semantic_features": self._semantic.get("semantic_features", []),
            "semantic_combo": self._semantic.get("semantic_combo", []),
            "level_why": list(self._level_why),
            "rounds": self._rounds,
            # 送检留痕（2号 20:40 要求）：这一句为什么进了第二级、当时窗口还剩多久
            "trigger_rule": self._feed.get("trigger_rule", ""),
            "in_window_s": self._feed.get("in_window_s", 0.0),
            "recheck_armed": self._feed.get("armed_before", False),
            "recheck_fed": self._feed.get("fed", False),
        }
        if accum:                                  # 只有真发生了才写，别污染常规路径
            scam_ev["accumulated"] = accum
            if accum.get("upgraded"):
                scam_ev["level_why"] = list(scam_ev.get("level_why") or []) + [
                    f"{accum['anchor_rule']} 锚点 + {accum['second']} → danger（60 秒内累积）"
                ]
        # 前两层没到 danger 才问 LLM（第三层只兜底，不抢活）
        if lvl != "danger" and self.llm is not None and getattr(self.llm, "available", False):
            try:
                if self.llm.submit(raw):
                    scam_ev["llm_pending"] = True
            except Exception:                                    # noqa: BLE001
                pass

        # 2号 文案表：命中诈骗话术 → alert + warn「这句话像是冒充客服」；
        # 判级 danger 时升成 danger（同一句既像诈骗又满足高危组合）。
        if lvl in ("warn", "danger") and rule_name:
            level_word = "danger" if lvl == "danger" else "warn"
            if lvl == "danger":
                self._alert_until = max(self._alert_until, now + self.alert_keep_s)
            return self._emit(PetEvent(
                "alert", f"这句话像是{rule_name}"[:24], level_word, scam_ev, now,
            ))
        # P3 语义层只提级、不单独报警（2号 21:45 定案：选 B）。
        # 语义层单独说 danger 时**不出 alert**，但已经写进 scam_ev 的
        # semantic_level/semantic_combo 里，留着给报告和后续 LLM 兜底用。
        # 理由：S1~S8 讲的是"施压句式"，单句「你现在立刻去银行」也能命中，
        # 独立报警会把正常人的急躁话误报成诈骗。

        return self._emit(PetEvent(
            "thinking", "听到了，正在判断…", "info",
            {**scam_ev, "buffered_s": self._buffered_s()}, now,
        ))

    # ------------------------------------------------------------------ 轮询
    def poll(self, now: float | None = None) -> PetEvent | None:
        """周期调用（100~500ms）：取复核结果、处理回落。"""
        now = time.time() if now is None else now

        # 0) 驱动复核器开轮：feed() 只往缓冲里塞样本，「要不要现在跑一批」由
        #    maybe_start() 决定（服务端是每个音频包调一次）。少了这一步，
        #    runs 永远是 0、thinking 必然超时——第一次联调就栽在这里。
        if self.rechecker is not None:
            try:
                starter = getattr(self.rechecker, "maybe_start", None)
                if callable(starter) and starter():
                    # 2号 拍板（12-06 15:56）：thinking 要有两句文案轮换，用户才知道
                    # "它在动"。这一句对应"4.04s 窗口已送上游"。
                    if self._thinking_since:
                        return self._emit(PetEvent(
                            "thinking", "正在比对这段声音…", "info",
                            {"text": self._raw[-1] if self._raw else "",
                             "asr_text": self._raw[-1] if self._raw else "",
                             "buffered_s": self._buffered_s(), "stage": "recheck"}, now))
            except Exception:                                    # noqa: BLE001
                pass

        # 1) 告警到点回落
        if self._alert_until and now >= self._alert_until:
            self._alert_until = 0.0
            return self._emit(PetEvent("listening", "在听", "info",
                                       {"text": self._raw[-1] if self._raw else ""}, now))

        # 2) thinking 超时：2号 21:45 定案 P2-② —— 连续 3 次拿不到结论才算"引擎掉了"，
        #    前两次继续 thinking 并重新计时（一句没结论就喊断线，等于把上游的抖动
        #    说成故障；而 thinking 一直不动又会让用户以为卡死）。
        if self._thinking_since and now - self._thinking_since > self.thinking_timeout_s:
            self._no_result_streak += 1
            self._thinking_since = now
            if self._no_result_streak >= self.error_after_failures:
                streak = self._no_result_streak
                self._no_result_streak = 0
                self._thinking_since = 0.0
                return self._emit(PetEvent(
                    "error", "复核超时，先按真人处理", "warn",
                    {"text": self._raw[-1] if self._raw else "",
                     "reason": "recheck_no_result", "failures": streak}, now))
            return self._emit(PetEvent(
                "thinking", "正在比对这段声音…", "info",
                {"text": self._raw[-1] if self._raw else "",
                 "asr_text": self._raw[-1] if self._raw else "",
                 "no_result_streak": self._no_result_streak, "stage": "recheck"}, now))

        # 3) 有新一轮结果就出结论；**没有分数时按失败类型分别计数**（2号 Q3-②）。
        if self.rechecker is not None:
            latest = self._latest()
            if latest is not None:
                rid = int(latest.get("round_id") or 0)
                p = self._p_from(latest)
                if rid != self._round_seen:
                    if p is not None:
                        self._round_seen = rid
                        self._thinking_since = 0.0
                        self._no_result_streak = 0      # 拿到结论就清零，别把历史失败累到下一次
                        self._streak_5xx = 0
                        self._streak_timeout = 0
                        return self._verdict(p, latest, now)
                    # 无分数：判它是 5xx 还是超时，分别累加（两路不混算）
                    self._round_seen = rid
                    kind = self._fail_kind(latest)
                    if kind == "5xx":
                        self._streak_5xx += 1
                        self._streak_timeout = 0
                        hit = self._streak_5xx >= self.error_after_5xx
                        streak, need = self._streak_5xx, self.error_after_5xx
                    else:
                        self._streak_timeout += 1
                        self._streak_5xx = 0
                        hit = self._streak_timeout >= self.error_after_timeout
                        streak, need = self._streak_timeout, self.error_after_timeout
                    self._no_result_streak = self._streak_5xx + self._streak_timeout
                    if hit:
                        self._streak_5xx = 0
                        self._streak_timeout = 0
                        self._no_result_streak = 0
                        self._thinking_since = 0.0
                        reason = "recheck_5xx" if kind == "5xx" else "recheck_timeout"
                        print(f"[pet] 连续 {streak} 次{kind} → 报 error（{reason}）", flush=True)
                        msg = "复核服务出错，先按真人处理" if kind == "5xx" else "复核超时，先按真人处理"
                        return self._emit(PetEvent(
                            "error", msg, "warn",
                            {"text": self._raw[-1] if self._raw else "",
                             "reason": reason, "failures": streak, "kind": kind,
                             "threshold": need}, now))

        # 4) 第三层（LLM）回来了：只有它把结论**升**到 warn/danger 才出声
        if self.llm is not None:
            got = None
            try:
                got = self.llm.poll()
            except Exception:                                    # noqa: BLE001
                got = None
            if got is not None:
                text, result = got
                lvl_llm = str((result or {}).get("level") or "none")
                if lvl_llm in ("warn", "danger"):
                    self._llm_level = lvl_llm
                    self._llm_reason = str((result or {}).get("reason") or "")
                    base = self._level if self._level in ("warn", "danger") else "none"
                    merged, why = _combine_cached(base, lvl_llm)
                    if merged in ("warn", "danger") and merged != self._level:
                        self._level, self._level_why = merged, why
                        if merged == "danger":
                            self._alert_until = max(self._alert_until, now + self.alert_keep_s)
                        return self._emit(PetEvent(
                            "alert",
                            "这段话术像是诈骗" if merged == "danger" else "这段话术有点可疑",
                            "danger" if merged == "danger" else "warn",
                            {"text": text, "asr_text": text, "scam_level": merged,
                             "llm_level": lvl_llm, "llm_reason": self._llm_reason,
                             "level_why": list(why), "rounds": self._rounds}, now))

        return None

    # ------------------------------------------------------------------ 内部
    def _allow_bubble(self, now: float) -> bool:
        """气泡节奏：同句 3 秒内不重复弹、整段 30 秒内最多 2 次。

        去重的是**气泡**，不是球的状态 —— 被压掉的那次仍然发 alert 事件
        （带 `bubble=False`），球保持 danger，危险窗口照常续期。
        """
        recent = [t for t in self._bubbles if now - t <= self.bubble_window_s]
        self._bubbles = deque(recent, maxlen=16)
        if recent and now - recent[-1] < self.bubble_dedup_s:
            return False
        if len(recent) >= self.bubble_max:
            return False
        self._bubbles.append(now)
        return True

    def _audio_level(self, p: float, direct: bool, now: float) -> str:
        """音频轴判级。**只给直判路径分层**，周期路径原样保留（`≥ai_threshold` 即 danger）。

        为什么分岔：周期路径的分是"12 秒里多批的中位"已经平滑过，越线就等于证据够；
        直判路径的单句分没有平滑，0.86 这种分很常见（真人也会蹦），单靠它报
        "这段声音像是合成的"会把正常通话吓人一跳——所以直判要 `p≥0.95` 一票，
        或者 10 秒内连续两句 `≥0.85`（真合成声不会只蹦一句）。

        直判**没有 warn 档**（12-13 改）：`鉴真基线测试\结果\验收\audio-sentence-scan.csv`
        实测真人 1.5 秒短句 `p` 最高到 **0.9275**（12 段里 p50 0.41），而合成声 1.5 秒
        最低 **0.9978**。也就是说 0.80~0.93 这一段全是"真人短句"的地盘，给个 warn
        等于在真人说话时闪黄球——演示幕 2 会直接翻车。要预警就看周期路径的灰区。
        """
        if direct:
            if p >= self.danger_pair_p:
                self._audio_hits.append((now, p))
            pair = [v for (t, v) in self._audio_hits
                    if now - t <= 10.0 and v >= self.danger_pair_p]
            if p >= self.danger_p or len(pair) >= 2:
                return "danger"
            return "none"
        return "danger" if p >= self.ai_threshold else "none"

    def _verdict(self, p: float, latest: dict, now: float) -> PetEvent:
        direct = bool(latest.get("direct", False))
        ev = {
            "voice_p": round(float(p), 3),
            "text": self._raw[-1] if self._raw else "",
            "asr_text": self._raw[-1] if self._raw else "",
            "rounds": self._rounds,
            "buffered_s": self._buffered_s(),
            # 5号 的角标：这条结论是"单句直判"还是"周期聚合"下来的。
            "direct": direct,
        }
        audio_lvl = self._audio_level(float(p), direct, now)
        ev["audio_level"] = audio_lvl
        # 诈骗告警优先：真人念诈骗话术是最典型的电诈场景（背稿/被胁迫也算），
        # 所以语音判"真人"不能把诈骗告警顶掉——只把 voice_p 并进证据、续命 6 秒。
        lvl = str((self._scam or {}).get("scam_level") or "none")
        rule_id = str((self._scam or {}).get("scam_rule") or "")
        rule_name = str((self._scam or {}).get("scam_name") or "")
        if lvl in ("warn", "danger") and rule_id and self._alert_until > now:
            # 4号 的验收点：文本命中 + 音频命中 = 一次 danger，证据里带两个来源，
            # 不各弹各的（否则现场一次说话弹两个气泡）。
            if audio_lvl == "danger" and lvl != "danger":
                lvl = "danger"
                ev["audio_merged"] = True
            self._alert_until = now + self.alert_keep_s
            if audio_lvl != "none":
                ev["bubble"] = self._allow_bubble(now)
            ev.update({"scam_level": lvl, "scam_rule": rule_id})
            return self._emit(PetEvent(
                "alert", f"这句话像是{rule_name}"[:24],
                "danger" if lvl == "danger" else "warn", ev, now,
            ))
        if audio_lvl != "none":
            self._alert_until = now + self.alert_keep_s
            ev.update({"scam_level": lvl, "scam_rule": rule_id})
            bubble = self._allow_bubble(now)
            ev["bubble"] = bubble
            if not bubble:
                self._bubble_suppressed += 1
            msg = "这段声音像是合成的" if audio_lvl == "danger" else "这段声音有点像合成的"
            return self._emit(PetEvent("alert", msg, audio_lvl, ev, now))
        ev.update({"scam_level": lvl, "scam_rule": rule_id})
        return self._emit(PetEvent("listening", "这句是真人说的", "info", ev, now))

    @staticmethod
    def _fail_kind(latest: dict) -> str:
        """把"没拿到分数"分成 5xx 与超时两类（2号 Q3-② 要求分开计数）。

        判断依据只有 `note`（`recheck.py` 在里面写了原因）：
          - `复核服务 HTTP 5xx: …`            → 5xx
          - `复核异常：TimeoutError/TimedOut…` → timeout
          - 其它（含 `复核服务 HTTP 4xx`）     → timeout（客户端侧问题居多，不作为"上游挂了"）
        """
        note = str(latest.get("note") or "")
        if "HTTP 5" in note or "HTTP 50" in note:
            return "5xx"
        return "timeout"

    def _latest(self) -> dict | None:
        try:
            latest = self.rechecker.latest() if hasattr(self.rechecker, "latest") else None
        except Exception:  # noqa: BLE001
            return None
        return latest if isinstance(latest, dict) else None

    @staticmethod
    def _p_from(latest: dict) -> float | None:
        for key in ("p_fake", "p"):
            v = latest.get(key)
            if isinstance(v, (int, float)) and v == v:      # 排除 NaN
                return float(v)
        return None

    def _buffered_s(self) -> float:
        try:
            return float(getattr(self.rechecker, "buffered_s", 0.0) or 0.0)
        except Exception:  # noqa: BLE001
            return 0.0

    def _emit(self, event: PetEvent) -> PetEvent:
        self._last_event = event
        if self.on_event is not None:
            try:
                self.on_event(event)
            except Exception:  # noqa: BLE001 前端回调炸了也不该拖死采集
                pass
        return event

    # ------------------------------------------------------------------ 诊断
    def snapshot(self) -> dict[str, Any]:
        return {
            "rounds": self._rounds,
            "last_text": self._raw[-1] if self._raw else "",
            "thinking": bool(self._thinking_since),
            "alert_until": round(self._alert_until, 3),
            "ai_threshold": self.ai_threshold,
            # A 路径 + B 修复的可见面（3号 要的两条计数器）
            "direct": self.direct,
            "danger_p": self.danger_p,
            "danger_pair_p": self.danger_pair_p,
            "feed_without_text": self._feed_without_text,
            "bubble_suppressed": self._bubble_suppressed,
            "audio_hits": [round(v, 3) for (_t, v) in self._audio_hits],
            "buffered_s": self._buffered_s(),
            "scam_level": self._level,
            "last_level": self._last_level,
            "dedup_dropped": self._dedup_dropped,
            "no_result_streak": self._no_result_streak,
            "streak_5xx": self._streak_5xx,
            "streak_timeout": self._streak_timeout,
            "error_after_5xx": self.error_after_5xx,
            "error_after_timeout": self.error_after_timeout,
            "error_after_failures": self.error_after_failures,
            "semantic_level": (self._semantic or {}).get("semantic_level", "none"),
            "llm_level": self._llm_level,
            # 两级触发的可观测面：窗口还剩多久、上一句为什么送检
            "prefilter": self.prefilter,
            "recheck_until": round(self._recheck_until, 3),
            "feed": dict(self._feed),
            "llm": (self.llm.snapshot() if self.llm is not None and hasattr(self.llm, "snapshot")
                    else (self.llm.judge.snapshot() if self.llm is not None and getattr(self.llm, "judge", None) else None)),
        }
