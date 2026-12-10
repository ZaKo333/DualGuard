# -*- coding: utf-8 -*-
"""CORS 白名单的自测：只放行本机回环源，别的源不放。

为什么要有这一段：5号 把静态预览从 8000 挪到 8010 之后，他的页面调
`http://127.0.0.1:8000/api/*` 就是**跨源**请求，浏览器会拦。放行回环端口是
最小代价的修法；但如果放行写成 `*`，局域网里别的机器就能借浏览器读我们的接口
（服务虽然只绑 127.0.0.1，但"只绑回环"不等于"只有我们能开页面"）。

跑：python tools/test_cors.py
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

os.environ.setdefault("SHENYING_STATE_DIR", str(Path(__file__).resolve().parents[1] / "out" / "_test_state"))

from fastapi.testclient import TestClient  # noqa: E402

from server.api.main import app  # noqa: E402

_OK = 0
_BAD = 0


def check(cond: bool, name: str, extra: str = "") -> None:
    global _OK, _BAD
    if cond:
        _OK += 1
        print(f"  [OK]   {name}")
    else:
        _BAD += 1
        print(f"  [FAIL] {name}{(' — ' + extra) if extra else ''}")


def acao(client: TestClient, origin: str) -> str:
    r = client.get("/healthz", headers={"Origin": origin})
    return r.headers.get("access-control-allow-origin", "")


def main() -> int:
    c = TestClient(app)
    print("CORS 白名单")
    for origin in ("http://127.0.0.1:8010", "http://localhost:8010", "http://127.0.0.1:5500"):
        got = acao(c, origin)
        check(got == origin, f"放行 {origin}", f"实际 {got!r}")

    print("别的一律不放")
    for origin in ("http://evil.example", "http://192.168.1.20:8010", "https://127.0.0.1:8010"):
        got = acao(c, origin)
        check(got == "", f"挡住 {origin}", f"实际 {got!r}")

    print("预检（浏览器真正会先发的那个 OPTIONS）")
    r = c.options(
        "/api/pet/state",
        headers={
            "Origin": "http://127.0.0.1:8010",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "x-api-key",
        },
    )
    check(r.status_code in (200, 204), "预检返回 200/204", f"实际 {r.status_code}")
    check(r.headers.get("access-control-allow-origin") == "http://127.0.0.1:8010", "预检带 allow-origin")
    allowed = (r.headers.get("access-control-allow-headers") or "").lower()
    check("x-api-key" in allowed or allowed == "*", "预检允许 x-api-key", f"实际 {allowed!r}")
    check("GET" in (r.headers.get("access-control-allow-methods") or ""), "预检允许 GET")

    print("没有 Origin 头时不应插入任何 CORS 响应头（普通请求不受影响）")
    r2 = c.get("/healthz")
    check("access-control-allow-origin" not in {k.lower() for k in r2.headers},
          "无 Origin 无 allow-origin")

    # 2号 2026-12-08 19:26 口径：/api/sessions 对外只给"3 票确认后的 high"首警，
    # `first_frame_high_ms`（第一帧过 enter_p）是内部观测，不许漏给前端——
    # 露出去页面会把它当告警时刻，和 ledger 的口径打架。
    print("会话公开字段（对外不泄漏内部首帧打点）")
    import server.api.main as api
    from server.core.session import Session

    fake = Session.__new__(Session)
    fake.summary = lambda: {"sid": "test-public-1", "first_alarm_ms": 1234,
                            "first_frame_high_ms": 700, "face_frames": 0}
    api.LIVE["test-public-1"] = fake
    try:
        rs = c.get("/api/sessions", headers={"X-API-Key": api.TOKEN})
        row = rs.json()["live"][0]
        check("first_frame_high_ms" not in row, "不泄漏 first_frame_high_ms", f"实际字段 {sorted(row)}")
        check(row.get("first_alarm_ms") == 1234, "保留 first_alarm_ms")
    finally:
        api.LIVE.pop("test-public-1", None)

    print(f"\n{_OK}/{_OK + _BAD} 通过")
    return 0 if _BAD == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
