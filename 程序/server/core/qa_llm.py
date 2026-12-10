# -*- coding: utf-8 -*-
"""防骗问答的"大模型兜底层"（`/api/qa/agent` 在知识库未命中时才调）。

为什么是"兜底"而不是"主力"：
    · 主力必须是本地知识库——赛场上可能没网，答案还要可溯源到卡片 id；
    · 模型只在"知识库没这张卡"时补一句人话，并明确标注「模型作答」，
      前端会把 `agent.mode` 显示成 llm，notice 也会提醒"关键信息以知识卡为准"。

配置沿用 `server/core/scam_llm.py` 那一套（`SHENYING_LLM_BASE_URL / _API_KEY / _MODEL`，
环境变量优先、其次 `secrets.bat`），一项都不新增——同一个 key 既判话术也答问题。

没有 key 时**一次网络都不发**，`available=False`、`disabled_reason` 说明缺什么。
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any

from server.core.scam_llm import LlmConfig, _extract_json, from_env

_SYSTEM_PROMPT = (
    "你是面向普通人的反诈助手。用户会描述一个可能遇到骗局的场景或直接提问。\n"
    "要求：\n"
    "1) 先给结论（是不是骗局、要不要停），再给 2~3 条具体动作；\n"
    "2) 动作要能立刻做（挂断、别转钱、拨 96110、找银行挂失、保留凭证）；\n"
    "3) 不确定就说不确定，不要编造机构、电话、法律条文；\n"
    "4) 已经转钱时优先讲止付（30 分钟内）。\n"
    "只输出一行 JSON，不要 markdown、不要解释：\n"
    '{"answer_short":"不超过30字的结论","answer_body":"2~4句中文，可用\\n分句",'
    '"level":"none|warn|danger"}\n'
    "level：danger=正在被骗/已经转钱；warn=可疑但还没到转账；none=正常咨询。"
)

NOTICE_LLM = ""  # 同 qa_faq.DEMO_NOTICE：主人要求不显示黄条


class QaLlm:
    """问答兜底。线程安全：无可变共享状态，每次调用自带超时。"""

    def __init__(self, config: LlmConfig | None = None, timeout_s: float = 8.0) -> None:
        self.cfg = config or from_env()
        self.timeout_s = float(timeout_s)
        self.last_error = ""
        self.calls = 0
        self.failures = 0

    @property
    def available(self) -> bool:
        return bool(self.cfg.endpoint and self.cfg.api_key)

    @property
    def disabled_reason(self) -> str:
        if not self.cfg.base_url:
            return "没有配置 SHENYING_LLM_BASE_URL（问答只用本地知识库）"
        if not self.cfg.api_key:
            return "没有配置 SHENYING_LLM_API_KEY（问答只用本地知识库）"
        return ""

    def snapshot(self) -> dict[str, Any]:
        return {"available": self.available, "model": self.cfg.model if self.available else "",
                "calls": self.calls, "failures": self.failures,
                "last_error": self.last_error, "disabled_reason": self.disabled_reason}

    def answer(self, question: str) -> dict[str, Any]:
        """返回 {ok, answer_short, answer_body, level, latency_ms, error}。"""
        q = (question or "").strip()[:600]
        if not q:
            return {"ok": False, "answer_short": "", "answer_body": "", "level": "none",
                    "latency_ms": 0.0, "error": "empty_question"}
        if not self.available:
            return {"ok": False, "answer_short": "", "answer_body": "", "level": "none",
                    "latency_ms": 0.0, "error": "not_available"}

        payload = json.dumps({
            "model": self.cfg.model,
            "temperature": 0.2,
            "max_tokens": 300,
            "messages": [
                {"role": "system", "content": _SYSTEM_PROMPT},
                {"role": "user", "content": q},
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
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                raw = resp.read().decode("utf-8", "replace")
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            self.failures += 1
            self.last_error = f"{type(exc).__name__}: {exc}"
            return {"ok": False, "answer_short": "", "answer_body": "", "level": "none",
                    "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
                    "error": self.last_error}
        ms = round((time.perf_counter() - t0) * 1000, 1)
        try:
            content = json.loads(raw)["choices"][0]["message"]["content"]
        except (json.JSONDecodeError, KeyError, IndexError, TypeError):
            self.failures += 1
            self.last_error = "响应结构不符合 OpenAI 格式"
            return {"ok": False, "answer_short": "", "answer_body": "", "level": "none",
                    "latency_ms": ms, "error": self.last_error}

        data = _extract_json(str(content))
        short = str(data.get("answer_short") or "").strip()
        body = str(data.get("answer_body") or "").strip()
        if not short and not body:
            self.failures += 1
            self.last_error = f"回答解析为空：{str(content)[:60]!r}"
            return {"ok": False, "answer_short": "", "answer_body": "", "level": "none",
                    "latency_ms": ms, "error": self.last_error}
        level = str(data.get("level") or "none").strip().lower()
        if level not in ("none", "warn", "danger"):
            level = "none"
        return {"ok": True, "answer_short": short[:60], "answer_body": body[:800],
                "level": level, "latency_ms": ms, "error": ""}


_SHARED: QaLlm | None = None


def shared() -> QaLlm:
    """进程内单例：`/api/qa/health` 与 `/api/qa/agent` 看同一份配置与计数。"""
    global _SHARED
    if _SHARED is None:
        _SHARED = QaLlm()
    return _SHARED
