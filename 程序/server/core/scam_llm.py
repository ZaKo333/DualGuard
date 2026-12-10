"""诈骗话术·LLM 兜底层（桌宠 P3 第三层）。

前两层都便宜、快、可解释，但都有盲区：规则怕换词，语义怕"没有施压词的长骗局"
（长线杀猪盘、慢热话术）。第三层只在**前两层都没到 danger** 时才问一次大模型，
一句话取舍：宁可多花 1~3 秒在"没定论"的句子上，也不要对大模型放任。

四条硬约束（都是踩过或算过的）：

1. **没有 key 就是没有**。`available=False` 时 `judge()` 立刻返回 `not_supported`，
   绝不重试、绝不打网络——桌宠是常驻进程，不能因为没配 key 就每隔几秒超时一次。
2. **不阻塞主链路**。`judge()` 是同步的，但调用它的是 `ScamLlmAsync` 里单独的
   daemon 线程；队列只有一格，新句子进来就顶掉旧的（晚到的结果对上一句已无意义）。
3. **输出必须是 JSON**。prompt 里写死 `{"level":"none|warn|danger","reason":"..."}`；
   解析失败一律按 `none` + `reason=parse_error`，不猜。
4. **只听不改**。LLM 的结论要过 `scam_semantic.combine()` 才能变成对外结论——
   单独 danger 只算 warn（与语义层同一条原则：单一弱层不定罪）。

配置来自环境或 `secrets.bat`（同上游 key 的做法）：
    SHENYING_LLM_BASE_URL   如 https://api.deepseek.com/v1（可写可不写 /v1）
    SHENYING_LLM_API_KEY
    SHENYING_LLM_MODEL      默认 deepseek-chat
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SECRETS_PATH = PROJECT_ROOT / "secrets.bat"

DEFAULT_MODEL = "deepseek-chat"
MAX_TEXT_CHARS = 400

_SYSTEM_PROMPT = (
    "你是电话诈骗话术分析器。只判断「这段话术的结构是否像诈骗」，不判断说话人是谁。\n"
    "只输出一行 JSON，不要解释、不要 markdown：\n"
    '{"level":"none|warn|danger","reason":"不超过20字的中文说明"}\n'
    "判定标准：\n"
    "- danger：同时具备「制造紧迫感」「要求保密或隔离」「冒充权威或熟人」「指挥转账/共享屏幕/报验证码」中的两项以上，"
    "或明确要求转账、充值、报验证码、安装远控软件。\n"
    "- warn：只有部分特征，或话术在铺垫（先不谈钱，但行为模式可疑）。\n"
    "- none：正常聊天、业务咨询、催收、营销但无欺诈结构。\n"
    "注意：正常的银行/快递/保险客服也会说「订单异常」「需要核实」，但不会要求转账或报验证码。"
)


@dataclass
class LlmConfig:
    base_url: str = ""
    api_key: str = ""
    model: str = DEFAULT_MODEL
    timeout_s: float = 3.0
    max_chars: int = MAX_TEXT_CHARS

    @property
    def endpoint(self) -> str:
        base = (self.base_url or "").rstrip("/")
        if not base:
            return ""
        if base.endswith("/chat/completions"):
            return base
        if not base.endswith("/v1"):
            base += "/v1"
        return base + "/chat/completions"


def _read_secrets() -> dict[str, str]:
    """从 secrets.bat 读（`set "K=V"` 或 `set K=V`），读不到就返回空。"""
    out: dict[str, str] = {}
    try:
        text = SECRETS_PATH.read_text(encoding="gbk", errors="ignore")
    except OSError:
        return out
    for line in text.splitlines():
        m = re.match(r'\s*set\s+"?([A-Za-z_][A-Za-z0-9_]*)=([^"\r\n]*)"?', line)
        if m:
            out[m.group(1).upper()] = m.group(2).strip()
    return out


def from_env() -> LlmConfig:
    """环境变量优先，其次 secrets.bat；都没有就是空配置（= 不可用）。"""
    sec = _read_secrets()
    base = os.getenv("SHENYING_LLM_BASE_URL") or sec.get("SHENYING_LLM_BASE_URL", "")
    key = os.getenv("SHENYING_LLM_API_KEY") or sec.get("SHENYING_LLM_API_KEY", "")
    model = os.getenv("SHENYING_LLM_MODEL") or sec.get("SHENYING_LLM_MODEL", "") or DEFAULT_MODEL
    timeout = float(os.getenv("SHENYING_LLM_TIMEOUT_S") or 3.0)
    return LlmConfig(base_url=base.strip(), api_key=key.strip(), model=model.strip(), timeout_s=timeout)


def _extract_json(text: str) -> dict:
    """从可能带 markdown 的回复里抠出第一个 JSON 对象。"""
    if not text:
        return {}
    m = re.search(r"\{.*?\}", text, re.S)
    if not m:
        return {}
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


class ScamLlmJudge:
    """一次一问的判定器。线程安全（无共享可变状态）。"""

    def __init__(self, config: LlmConfig | None = None) -> None:
        self.cfg = config or from_env()
        self.last_error = ""
        self.calls = 0
        self.failures = 0

    @property
    def available(self) -> bool:
        return bool(self.cfg.endpoint and self.cfg.api_key)

    @property
    def disabled_reason(self) -> str:
        if not self.cfg.base_url:
            return "没有配置 SHENYING_LLM_BASE_URL"
        if not self.cfg.api_key:
            return "没有配置 SHENYING_LLM_API_KEY"
        return ""

    # ------------------------------------------------------------------ 判定
    def judge(self, text: str) -> dict:
        """返回 {level, reason, latency_ms, error}。不可用时 level=not_supported。"""
        body_text = (text or "").strip()[: self.cfg.max_chars]
        if not body_text:
            return {"level": "none", "reason": "空文本", "latency_ms": 0.0, "error": ""}
        if not self.available:
            return {"level": "not_supported", "reason": self.disabled_reason,
                    "latency_ms": 0.0, "error": "not_available"}

        payload = json.dumps({
            "model": self.cfg.model,
            "temperature": 0,
            "max_tokens": 80,
            "messages": [
                {"role": "system", "content": _SYSTEM_PROMPT},
                {"role": "user", "content": body_text},
            ],
        }, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            self.cfg.endpoint, data=payload,
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {self.cfg.api_key}"},
            method="POST",
        )
        t0 = time.perf_counter()
        self.calls += 1
        try:
            with urllib.request.urlopen(req, timeout=self.cfg.timeout_s) as resp:
                raw = resp.read().decode("utf-8", "replace")
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            self.failures += 1
            self.last_error = f"{type(exc).__name__}: {exc}"
            return {"level": "none", "reason": "调用失败", "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
                    "error": self.last_error}
        ms = round((time.perf_counter() - t0) * 1000, 1)

        try:
            outer = json.loads(raw)
            content = outer["choices"][0]["message"]["content"]
        except (json.JSONDecodeError, KeyError, IndexError, TypeError):
            self.failures += 1
            self.last_error = "响应结构不符合 OpenAI 格式"
            return {"level": "none", "reason": "响应格式异常", "latency_ms": ms, "error": self.last_error}

        data = _extract_json(content)
        level = str(data.get("level") or "").strip().lower()
        if level not in ("none", "warn", "danger"):
            self.failures += 1
            self.last_error = f"level 非法：{content[:60]!r}"
            return {"level": "none", "reason": "parse_error", "latency_ms": ms, "error": self.last_error}
        return {"level": level, "reason": str(data.get("reason") or "")[:40], "latency_ms": ms, "error": ""}

    # ------------------------------------------------------------------ 诊断
    def snapshot(self) -> dict:
        return {
            "available": self.available,
            "disabled_reason": self.disabled_reason,
            "model": self.cfg.model,
            "calls": self.calls,
            "failures": self.failures,
            "last_error": self.last_error,
        }


@dataclass
class _Slot:
    text: str = ""
    result: dict | None = None
    submitted_at: float = 0.0


class ScamLlmAsync:
    """单槽后台判定：主链路只 `submit()`，`poll()` 取结果。

    队列只有一格——新句子进来直接顶掉旧的。桌宠关心的是"最近这句像不像"，
    不是把每句都判完。
    """

    def __init__(self, judge: ScamLlmJudge | None = None) -> None:
        self.judge = judge or ScamLlmJudge()
        self._slot = _Slot()
        self._cond = threading.Condition()
        self._stop = False
        self._thread: threading.Thread | None = None
        self.dropped = 0

    @property
    def available(self) -> bool:
        return self.judge.available

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="scam-llm", daemon=True)
        self._thread.start()

    def submit(self, text: str) -> bool:
        if not self.available or not (text or "").strip():
            return False
        with self._cond:
            if self._slot.result is None and self._slot.text:
                self.dropped += 1
            self._slot.text = text.strip()[: self.judge.cfg.max_chars]
            self._slot.result = None
            self._slot.submitted_at = time.time()
            self._cond.notify()
        return True

    def poll(self) -> tuple[str, dict] | None:
        """有结果就返回 (文本, 结果) 并清空槽位。"""
        with self._cond:
            if self._slot.result is None:
                return None
            text, result = self._slot.text, self._slot.result
            self._slot.result = None
            self._slot.text = ""
            return text, result

    def pending(self) -> bool:
        with self._cond:
            return bool(self._slot.text) and self._slot.result is None

    def close(self) -> None:
        with self._cond:
            self._stop = True
            self._cond.notify_all()

    def _run(self) -> None:
        while True:
            with self._cond:
                while not self._stop and not self._slot.text:
                    self._cond.wait(timeout=0.5)
                if self._stop:
                    return
                text = self._slot.text
            try:
                result = self.judge.judge(text)
            except Exception as exc:                     # noqa: BLE001 判定器炸了不能拖死线程
                result = {"level": "none", "reason": "异常", "latency_ms": 0.0,
                          "error": f"{type(exc).__name__}: {exc}"}
            with self._cond:
                self._slot.result = result
                self._slot.text = text
