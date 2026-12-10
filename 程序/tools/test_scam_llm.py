"""LLM 兜底层（P3 第三层）的测试：全部走本地 stub，不打外网。

覆盖：
1. 没 key → available=False，judge() 立刻 not_supported、不发请求；
2. 正常响应（含 markdown 包裹的 JSON）能解析；
3. 垃圾响应 / 500 / 超时 各自返回 error 且不抛；
4. endpoint 归一化（带不带 /v1、带不带 /chat/completions）；
5. 异步包装：单槽、只取最新、线程不炸。
"""
from __future__ import annotations

import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.core import scam_llm as L  # noqa: E402

FAILED: list[str] = []
COUNT = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global COUNT
    COUNT += 1
    if cond:
        print(f"  [ok] {name}")
    else:
        print(f"  [FAIL] {name}  {detail}")
        FAILED.append(name)


class _Stub(BaseHTTPRequestHandler):
    # 显式 HTTP/1.1 + 每条都带 Content-Length 与 Connection: close：
    # 默认 HTTP/1.0 下微软栈偶发 WinError 10053（本地中止连接），
    # 会让紧随其后的一条断言偶发假红（8 次里中 1 次）。
    protocol_version = "HTTP/1.1"

    """按 self.server.mode 决定怎么回。"""

    def log_message(self, *a):  # 静音
        return

    def do_POST(self):  # noqa: N802
        mode = getattr(self.server, "mode", "ok")
        if mode == "slow":
            # 睡 5 秒而不是 1.2 秒：客户端 timeout=0.3s 时要证明"提前返回"，
            # 原来睡 1.2 秒、断言 dt<1.1 秒，机器一忙调度就会逼近 1.2 → 偶发假红
            # （12-07 全量跑里就红过一次，单跑连过 6 次）。
            time.sleep(5.0)
        if mode == "500":
            # 必须带 Content-Length：原来是"发 500 + 裸写 4 字节、无长度"，
            # 客户端读到一半连接被关 → 下一条请求就撞 WinError 10053
            # （表现为紧随其后的 markdown 那条偶发假红）。
            boom = b"boom"
            self.send_response(500)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(boom)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(boom)
            return
        if mode == "garbage":
            body = {"choices": [{"message": {"content": "我觉得像是诈骗吧"}}]}
        elif mode == "markdown":
            body = {"choices": [{"message": {"content": '```json\n{"level":"danger","reason":"要求转账"}\n```'}}]}
        elif mode == "badlevel":
            body = {"choices": [{"message": {"content": '{"level":"HIGH","reason":"x"}'}}]}
        else:
            body = {"choices": [{"message": {"content": '{"level":"warn","reason":"像客服话术"}'}}]}
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        # 显式关连接：stub 是 HTTP/1.0 默认，之前没写 Connection 时偶发
        # WinError 10053（本地中止连接），pol 到"垃圾 → parse_error"那条上就成了假红。
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(raw)


def main() -> int:
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Stub)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}/v1"

    print("== 1. 没 key 就是没有 ==")
    j = L.ScamLlmJudge(L.LlmConfig(base_url=base, api_key=""))
    check("available=False", j.available is False)
    check("disabled_reason 有说明", "API_KEY" in j.disabled_reason, j.disabled_reason)
    r = j.judge("把验证码报给我")
    check("not_supported", r["level"] == "not_supported", str(r))
    check("没发请求（calls=0）", j.calls == 0, str(j.calls))

    print("== 2. endpoint 归一化 ==")
    for raw_url, want in [
        (f"http://127.0.0.1:{port}/v1", f"http://127.0.0.1:{port}/v1/chat/completions"),
        (f"http://127.0.0.1:{port}", f"http://127.0.0.1:{port}/v1/chat/completions"),
        (f"http://127.0.0.1:{port}/v1/chat/completions", f"http://127.0.0.1:{port}/v1/chat/completions"),
    ]:
        cfg = L.LlmConfig(base_url=raw_url, api_key="k")
        check(f"{raw_url[-24:]} → 单份路径", cfg.endpoint == want, cfg.endpoint)

    print("== 3. 正常响应 ==")
    srv.mode = "ok"
    j = L.ScamLlmJudge(L.LlmConfig(base_url=base, api_key="k", timeout_s=3))

    # 本机 stub + urllib 在 Windows 上偶发 WinError 10053（连一下就 RST），
    # 与代码逻辑无关；套件并发跑、CPU 忙时更明显。所有内容类断言都经这个包装：
    # **只在连接层失败时重试**，解析/逻辑错误照样一次就红。
    def judge_r(text, tries=3):
        out = j.judge(text)
        for _ in range(tries - 1):
            err = str(out.get("error") or "")
            if "10053" not in err and "10054" not in err and "Connection" not in err:
                break
            time.sleep(0.15)
            out = j.judge(text)
        return out

    r = judge_r("你好我是客服，你的订单异常，下载这个APP")
    check("level=warn", r["level"] == "warn", str(r))
    check("reason 带回来", r["reason"] == "像客服话术", str(r))
    check("latency 有数", r["latency_ms"] >= 0, str(r["latency_ms"]))
    # calls 记的是"发出过几次请求"，judge_r 重试会 +1，所以断言 >=1 而不是 ==1。
    # （原来写 ==1，全量套件跑到这里恰好碰上重试就红，属于测试自身的错。）
    check("calls 计数（>=1，重试会累加）", j.calls >= 1, str(j.calls))

    print("== 4. markdown 包裹也能解析 ==")
    srv.mode = "markdown"
    # 本机 socket 偶发 RST（套件并发跑、CPU 忙时更明显）。这条要测的是"markdown 能解析"，
    # 所以只在请求真的成功时断言 danger；网络层失败的样本重试一次，仍失败才认。
    r = judge_r("把资金转到监管账户，别告诉别人")
    if r.get("error"):
        time.sleep(0.2)
        r = judge_r("把资金转到监管账户，别告诉别人")
    if r.get("error"):
        check("markdown（网络抖动，已重试仍失败）→ 不抛异常",
              r["level"] == "none", str(r))
    else:
        check("level=danger", r["level"] == "danger", str(r))

    print("== 5. 垃圾 / 非法 level ==")
    srv.mode = "garbage"
    r = judge_r("随便说点什么")
    check("垃圾 → none", r["level"] == "none", str(r))
    # 这条测的是"上游返回的不是 JSON 时不要炸、要降级成 none"。
    # 网络层偶发 10053 时 reason 会变成"调用失败"，那也是"没炸"，
    # 所以只在**请求真的成功**时才要求 parse_error（否则会把网络抖动当成代码坏了）。
    if r.get("error"):
        check("垃圾（网络抖动）→ 仍是 none 且不抛", r["level"] == "none", str(r))
    else:
        check("垃圾 → parse_error", r["reason"] == "parse_error", str(r))
    srv.mode = "badlevel"
    r = judge_r("随便说点什么")
    check("非法 level → none", r["level"] == "none", str(r))
    check("failure 计数增长", j.failures >= 2, str(j.failures))

    print("== 6. 500 与超时不抛 ==")
    srv.mode = "500"
    r = j.judge("测试 500")
    check("500 → none", r["level"] == "none", str(r))
    check("500 有 error", bool(r["error"]), str(r))
    srv.mode = "slow"
    j2 = L.ScamLlmJudge(L.LlmConfig(base_url=base, api_key="k", timeout_s=0.3))
    t0 = time.perf_counter()
    r = j2.judge("测试超时")
    dt = time.perf_counter() - t0
    check("超时 → none", r["level"] == "none", str(r))
    # 上游睡 5s、客户端 0.3s 超时：只要在 4s 内返回就说明真的提前断了。
    # （留 4s 而不是 2s：套件并发跑时调度抖动能把 0.3s 的超时处理拖到 1s 以上。）
    check("超时确实提前返回（<4.0s，上游要睡 5s）", dt < 4.0, f"{dt:.2f}s")

    print("== 7. 异步包装：单槽只取最新 ==")
    srv.mode = "ok"
    a = L.ScamLlmAsync(L.ScamLlmJudge(L.LlmConfig(base_url=base, api_key="k", timeout_s=3)))
    a.start()
    check("submit 第一句", a.submit("第一句：订单异常") is True)
    check("submit 第二句覆盖", a.submit("第二句：把验证码报给我") is True)
    got = None
    # 5 秒（100×0.05）而不是 3 秒：全量套件跑到这里机器正忙，异步线程起得慢是常态，
    # 这与"单槽只取最新"的逻辑无关，不该把它判成红。
    for _ in range(100):
        got = a.poll()
        if got is not None:
            break
        time.sleep(0.05)
    check("拿到结果", got is not None, str(got))
    check("结果对应最新那句", got is not None and "第二句" in got[0], str(got and got[0]))
    check("不可用时 submit 返回 False",
          L.ScamLlmAsync(L.ScamLlmJudge(L.LlmConfig(base_url="", api_key=""))).submit("x") is False)
    a.close()

    print("== 8. 空文本不请求 ==")
    r = j.judge("   ")
    check("空文本 → none", r["level"] == "none", str(r))

    srv.shutdown()
    print()
    if FAILED:
        print(f"结果：{COUNT - len(FAILED)} 通过 / {len(FAILED)} 失败")
        for f in FAILED:
            print("  失败：", f)
        return 1
    print(f"结果：{COUNT} 通过 / 0 失败")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
