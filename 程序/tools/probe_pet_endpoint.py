# -*- coding: utf-8 -*-
"""桌宠事件端点冒烟：POST → GET → WS 三件事一次跑完。

前置：服务端在 8000（新代码已加载）。令牌从 secrets.bat 读。
"""

from __future__ import annotations

import json
import re
import sys
import threading
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

from server.core.pet_publish import PetPublisher  # noqa: E402

BASE = "http://127.0.0.1:8000"


def token() -> str:
    txt = (HERE / "secrets.bat").read_text(encoding="gbk", errors="ignore")
    m = re.search(r'set\s+"?SHENYING_TOKEN=([^\s"]+)', txt)
    return m.group(1) if m else ""


def get(path: str, tok: str) -> dict:
    req = urllib.request.Request(BASE + path, headers={"X-API-Key": tok})
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read())


def main() -> int:
    tok = token()
    print("token =", (tok[:6] + "…") if tok else "(空)")
    got: list[dict] = []
    err: list[str] = []

    # ---- WS 订阅（后台线程）----
    def ws_listen() -> None:
        try:
            from websockets.sync.client import connect
        except Exception as exc:  # noqa: BLE001
            err.append(f"websockets 不可用：{exc}")
            return
        try:
            with connect(f"ws://127.0.0.1:8000/ws/pet?token={tok}", open_timeout=5) as ws:
                # hello + 连上时的当前快照先来，之后每条事件一条 —— 所以要读到
                # 出现 alert 为止（早先按"收满 2 条就退"写，永远只拿到前两条）。
                for _ in range(8):
                    raw = ws.recv(timeout=6)
                    msg = json.loads(raw)
                    got.append(msg)
                    if msg.get("status") == "alert":
                        break
        except Exception as exc:  # noqa: BLE001
            err.append(f"{type(exc).__name__}: {exc}")

    t = threading.Thread(target=ws_listen, daemon=True)
    t.start()
    time.sleep(1.0)   # 让 WS 先握手，才能收到推过来的事件

    # ---- POST（走桌宠同一条路：PetPublisher）----
    pub = PetPublisher(BASE, timeout=3.0).start()
    evs = [
        {"status": "listening", "message": "这句是真人说的", "message_level": "info",
         "evidence": {"voice_p": 0.12}, "ts": time.time()},
        {"status": "alert", "message": "这段声音像是合成的", "message_level": "danger",
         "evidence": {"voice_p": 0.93, "asr_text": "把验证码告诉我"}, "ts": time.time()},
    ]
    for e in evs:
        kept = pub.publish(e)
        print(f"  publish({e['status']}) → kept={kept}")
        time.sleep(0.6)
    time.sleep(1.0)
    print("  publisher stats:", pub.stats())
    t.join(timeout=8)
    pub.close()

    ok = True

    def report(cond: bool, label: str, extra: str = "") -> None:
        nonlocal ok
        print(("  [OK]   " if cond else "  [FAIL] ") + label + (f"  {extra}" if extra else ""))
        ok = ok and cond

    st = get("/api/pet/state", tok)
    print("state =", json.dumps(st, ensure_ascii=False)[:200])
    report(st.get("status") == "alert", "GET /api/pet/state 是最新那条（alert）")
    report(st.get("message") == "这段声音像是合成的", "message 原样返回")
    report(isinstance(st.get("age_s"), (int, float)), "带 age_s")

    hist = get("/api/pet/history", tok)
    items = hist.get("items", hist if isinstance(hist, list) else [])
    print(f"history = {len(items)} 条")
    report(len(items) >= 2, "GET /api/pet/history 至少 2 条")

    print(f"ws 收到 {len(got)} 条：{[g.get('type', '?') for g in got]}")
    if err:
        print("  ws 错误：", err[:2])
    report(any(g.get("type") == "hello" for g in got), "WS 先发 hello")
    report(any(g.get("status") == "alert" for g in got), "WS 收到 alert 推送")
    if err:
        ok = False

    print()
    print("全部通过" if ok else "有失败项")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
