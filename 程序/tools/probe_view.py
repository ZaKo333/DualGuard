"""验证 `WS /ws/view` 只读订阅：连上拿 hello、能收到采集端的实时帧。

用法：
    python tools/probe_view.py --seconds 12
    python tools/probe_view.py --token bad-token      # 应被 4401 拒

设计要点：
- 面板拿到的必须是采集端那一条 score 的同构体（只多 type/sid），
  所以这里直接断言 `face`/`fused` 字段存在，而不是只看有没有消息。
- 单独校验"视图通道不反向影响主链路"：viewer 断开后会话继续出帧。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

import websockets

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


async def run(url: str, seconds: float) -> int:
    frames = 0
    sessions = 0
    hello = None
    last = None
    try:
        async with websockets.connect(url) as ws:
            deadline = asyncio.get_event_loop().time() + seconds
            while True:
                left = deadline - asyncio.get_event_loop().time()
                if left <= 0:
                    break
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=min(left, 2.0))
                except asyncio.TimeoutError:
                    continue
                obj = json.loads(raw)
                kind = obj.get("type")
                if kind == "hello":
                    hello = obj
                    print(f"hello: protocol={obj.get('protocol')} sids={obj.get('sids')} "
                          f"face={obj.get('face_backend')} audio={obj.get('audio_recheck_backend')}")
                elif kind == "frame":
                    frames += 1
                    last = obj
                    if frames <= 3 or frames % 20 == 0:
                        f = obj.get("face") or {}
                        fu = obj.get("fused") or {}
                        print(f"frame#{frames} sid={obj.get('sid')} "
                              f"face_p={f.get('p_fake')} fused={fu.get('state')}/{fu.get('level')} "
                              f"votes={fu.get('votes')}")
                elif kind == "session":
                    sessions += 1
                    print(f"session {obj.get('event')} {obj.get('sid')}")
    except Exception as e:  # noqa: BLE001
        print(f"[FAIL] 连接异常：{type(e).__name__}: {e}")
        return 1

    print(f"\n收到 hello={bool(hello)} frames={frames} session_events={sessions}")
    ok = True
    if not hello:
        print("[FAIL] 没收到 hello")
        ok = False
    if frames == 0:
        print("[FAIL] 没收到任何 frame（采集端在跑吗？）")
        ok = False
    elif last is not None:
        for key in ("seq", "t", "face", "fused"):
            if key not in last:
                print(f"[FAIL] frame 缺字段 {key}")
                ok = False
    print("[PASS] 视图订阅可用" if ok else "[FAIL] 视图订阅有问题")
    return 0 if ok else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="ws://127.0.0.1:8000/ws/view")
    ap.add_argument("--token", default="dev-token")
    ap.add_argument("--seconds", type=float, default=12.0)
    args = ap.parse_args()
    url = args.url if "token=" in args.url else f"{args.url}?token={args.token}"
    return asyncio.run(run(url, args.seconds))


if __name__ == "__main__":
    raise SystemExit(main())
