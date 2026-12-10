# -*- coding: utf-8 -*-
"""`qa_llm`（问答兜底层）与 `qa_faq` 新增分支的回归。

跑法：
    python tools\\test_qa_llm.py
"""

from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.core import qa_faq, qa_llm  # noqa: E402
from server.core.scam_llm import LlmConfig  # noqa: E402

ok = 0
bad = 0


def check(cond: bool, name: str, extra: str = "") -> None:
    global ok, bad
    if cond:
        ok += 1
        print(f"  [ok] {name}")
    else:
        bad += 1
        print(f"  [xx] {name}  {extra}")


class _Stub(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    content = ""
    status = 200

    def do_POST(self) -> None:  # noqa: N802
        n = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(n)
        body = json.dumps({"choices": [{"message": {"content": _Stub.content}}]},
                          ensure_ascii=False).encode("utf-8")
        self.send_response(_Stub.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_a) -> None:
        pass


def _serve() -> tuple[HTTPServer, str]:
    srv = HTTPServer(("127.0.0.1", 0), _Stub)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_port}"


def main() -> int:
    print("== 1. 没 key 时一次网络都不发 ==")
    cfg = LlmConfig(base_url="", api_key="", model="m")
    q = qa_llm.QaLlm(cfg)
    check(not q.available, "没 base_url → 不可用")
    r = q.answer("被骗了怎么办")
    check(r["ok"] is False and r["error"] == "not_available", "直接返回 not_available", str(r))
    check(q.calls == 0, "calls 仍为 0（没发请求）", str(q.calls))
    check("SHENYING_LLM_BASE_URL" in q.disabled_reason, "禁用原因说清缺什么", q.disabled_reason)

    print("== 2. 正常回答 ==")
    srv, base = _serve()
    try:
        _Stub.content = json.dumps({"answer_short": "这是典型冒充公检法，先挂断",
                                    "answer_body": "1) 挂断\n2) 拨 96110\n3) 不要转钱",
                                    "level": "danger"}, ensure_ascii=False)
        q2 = qa_llm.QaLlm(LlmConfig(base_url=base, api_key="k", model="stub-model"), timeout_s=4.0)
        check(q2.available, "有 base_url + key → 可用")
        r2 = q2.answer("有人打电话说我的身份证涉案")
        check(r2["ok"] and r2["level"] == "danger", "解析出 level=danger", str(r2))
        check("挂断" in r2["answer_short"], "取到 answer_short", r2["answer_short"])
        check(q2.calls == 1, "calls=1", str(q2.calls))

        print("== 3. markdown 包裹也能抠 ==")
        _Stub.content = '```json\n{"answer_short":"可疑","answer_body":"先别转","level":"warn"}\n```'
        r3 = q2.answer("快递丢了让我加群理赔")
        check(r3["ok"] and r3["level"] == "warn", "markdown 里的 JSON 能解析", str(r3))

        print("== 4. 垃圾回答不崩、不冒充成功 ==")
        _Stub.content = "抱歉，我不能回答这个问题。"
        r4 = q2.answer("随便问问")
        check(r4["ok"] is False and r4["error"], "解析为空 → ok=False 且带 error", str(r4))
        check(q2.failures >= 1, "failures 计数 +1", str(q2.failures))
        snap = q2.snapshot()
        check(snap["available"] and snap["model"] == "stub-model", "snapshot 带可用状态与模型名", str(snap))
    finally:
        srv.shutdown()

    print("== 5. 寒暄识别不吞真问题 ==")
    check(qa_faq.is_greeting("你好"), "『你好』是寒暄")
    check(qa_faq.is_greeting("您好呀~"), "『您好呀~』是寒暄")
    check(not qa_faq.is_greeting("你好，我被骗了"), "『你好，我被骗了』不是寒暄")
    check(not qa_faq.is_greeting("被骗了怎么办"), "『被骗了怎么办』不是寒暄")
    check(not qa_faq.is_greeting(""), "空串不是寒暄")

    print("== 6. 真知识库：两句最常见的问法都要命中 ==")
    import io
    kb = json.load(io.open(ROOT / "data" / "kb.json", encoding="utf-8"))
    items = kb["items"]
    item, sc = qa_faq.best_match(items, "被骗了怎么办")
    check(item is not None and item["id"] == "kb-after-scam", "『被骗了怎么办』→ kb-after-scam", str(item and item.get("id")))
    item2, _ = qa_faq.best_match(items, "我已经转钱了还能追回吗")
    check(item2 is not None and item2["id"] == "kb-after-scam", "『已经转钱了还能追回吗』→ kb-after-scam", str(item2 and item2.get("id")))
    item3, _ = qa_faq.best_match(items, "有人让我把验证码报给他")
    check(item3 is not None and item3["id"] == "kb-code", "验证码那句仍归 kb-code（没被新卡抢走）", str(item3 and item3.get("id")))

    print("== 7. 未命中的形状不变（前端按 risk_flags 画红标）==")
    p_not = qa_faq.answer_payload(items, "今天天气怎么样", 3)
    check(p_not["risk_flags"] == ["not_found"], "无关问题仍是 not_found", str(p_not["risk_flags"]))
    p_gr = qa_faq.answer_payload(items, "你好", 2)
    check(p_gr["topic"]["id"] == "greeting", "寒暄 → topic.id=greeting", str(p_gr.get("topic")))
    check(p_gr["risk_flags"] == [], "寒暄不带 not_found", str(p_gr["risk_flags"]))
    check(len(p_gr["related_queries"]) >= 3, "寒暄给三张卡当 chip", str(p_gr["related_queries"]))
    p_hit = qa_faq.answer_payload(items, "被骗了怎么办", 4)
    check(p_hit["topic"]["id"] == "kb-after-scam", "命中新卡", str(p_hit.get("topic")))
    check(p_hit["topic"]["layer_name"] == "已经被骗", "层名有中文（不显示 after_scam 裸 key）", str(p_hit["topic"]))

    print(f"\n== {ok} 通过 / {bad} 失败 ==")
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
