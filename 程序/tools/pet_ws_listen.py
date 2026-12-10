# -*- coding: utf-8 -*-
"""订阅 `ws://127.0.0.1:8000/ws/pet` 并把每条事件写进日志。

用途：桌宠推事件时，用它当"前端替身"看有没有真的发出来。
    python tools\\pet_ws_listen.py --seconds 150 --out out\\pet_ws_live.log
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]


def token() -> str:
    env = __import__("os").getenv("SHENYING_TOKEN", "").strip()
    if env:
        return env
    p = HERE / "secrets.bat"
    if not p.exists():
        return ""
    m = re.search(r'set\s+"?SHENYING_TOKEN=([^\s"]+)', p.read_text(encoding="gbk", errors="ignore"))
    return m.group(1) if m else ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="ws://127.0.0.1:8000/ws/pet")
    ap.add_argument("--seconds", type=float, default=120.0)
    ap.add_argument("--out", default="out/pet_ws_live.log")
    args = ap.parse_args()

    out = Path(args.out)
    if not out.is_absolute():
        out = HERE / out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("", encoding="utf-8")

    from websockets.sync.client import connect

    url = f"{args.url}?token={token()}"
    end = time.monotonic() + args.seconds
    n = 0
    with connect(url, open_timeout=5) as ws:
        while time.monotonic() < end:
            try:
                raw = ws.recv(timeout=2)
            except TimeoutError:
                continue
            except Exception as exc:  # noqa: BLE001 - 服务端重启/关窗都走这里
                with out.open("a", encoding="utf-8") as f:
                    f.write(f"[{time.strftime('%H:%M:%S')}] 连接结束：{type(exc).__name__}\n")
                break
            n += 1
            try:
                msg = json.loads(raw)
            except Exception:  # noqa: BLE001
                msg = {"raw": raw[:200]}
            line = (f"[{time.strftime('%H:%M:%S')}] {msg.get('type', '?')} "
                    f"status={msg.get('status')} level={msg.get('message_level')} "
                    f"msg={msg.get('message')!r} "
                    f"voice_p={(msg.get('evidence') or {}).get('voice_p')} "
                    f"scam={(msg.get('evidence') or {}).get('scam_level')}")
            with out.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
    with out.open("a", encoding="utf-8") as f:
        f.write(f"# 共 {n} 条，结束于 {time.strftime('%H:%M:%S')}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
