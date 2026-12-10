# -*- coding: utf-8 -*-
"""免令牌白名单的契约测试（2026-12-09 补）。

为什么要这个：白名单是"哪些端点不带 token 也能打"的唯一开关，写错一行的后果是
把会话/模型信息暴露给同一台机器上的任何网页。2号、5号、我三个人都在改这块，
靠记忆守不住，用它钉死。

判据：白名单里的路径**不带** token 时不能回 401；名单外面的一律 401。
不判 200 —— 有些端点依赖运行态（连不上上游、没装模型）会回 503/500，
那仍然是"过了鉴权"，与泄漏无关。
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# 别碰真机的设置/账本：进程内起 app 之前先重定向 LOCALAPPDATA
_TMP = tempfile.TemporaryDirectory(prefix="dsh_free_")
os.environ["LOCALAPPDATA"] = _TMP.name

from fastapi.testclient import TestClient  # noqa: E402

from server.api.main import app  # noqa: E402

PASS = FAIL = 0


def check(name: str, cond: bool, extra: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [ok] {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name}" + (f" — {extra}" if extra else ""))


# 免令牌（GET）—— 与 server/api/main.py 的白名单逐条对应
FREE_GET = [
    "/api/stats",
    "/api/stats/sessions",
    "/api/kb",
    "/api/pet/settings",
    "/api/pet/consent",
    "/api/qa/health",
    "/api/qa/suggestions",
]

# 需要令牌的（名单外）
PROTECTED_GET = [
    "/api/sessions",
    "/api/model-info",
    "/api/pet/state",
]


def main() -> int:
    c = TestClient(app)

    print("== 免令牌 GET：不能回 401 ==")
    for path in FREE_GET:
        r = c.get(path)
        check(f"{path} 不带 token 不回 401", r.status_code != 401, f"实际 {r.status_code}")

    print("== 名单外的 GET：必须 401 ==")
    for path in PROTECTED_GET:
        r = c.get(path)
        check(f"{path} 不带 token 必须 401", r.status_code == 401, f"实际 {r.status_code}")

    print("== 写操作 ==")
    # qa/agent 是免令牌的 POST（页面直接问），别的写操作都要令牌
    r = c.post("/api/qa/agent", json={"question": "你好"})
    check("POST /api/qa/agent 不只因缺 token 被拒", r.status_code != 401, f"实际 {r.status_code}")
    r = c.post("/api/pet/consent", json={"kind": "mic"})
    check("POST /api/pet/consent 不带 token 必须 401", r.status_code == 401, f"实际 {r.status_code}")
    r = c.put("/api/pet/settings", json={"listen_enabled": True})
    check("PUT /api/pet/settings 不带 token 必须 401", r.status_code == 401, f"实际 {r.status_code}")
    r = c.delete("/api/pet/consent")
    check("DELETE /api/pet/consent 不带 token 必须 401", r.status_code == 401, f"实际 {r.status_code}")

    print("== 带 token 之后同一批要放行（不能反过来挡死自己人） ==")
    key = os.environ.get("SHENYING_API_KEY") or "dev-token"
    h = {"Authorization": f"Bearer {key}"}
    for path in PROTECTED_GET:
        r = c.get(path, headers=h)
        check(f"{path} 带 token 不回 401", r.status_code != 401, f"实际 {r.status_code}")

    print(f"\n结果：{PASS} 通过 / {FAIL} 失败")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    code = main()
    _TMP.cleanup()
    sys.exit(code)
