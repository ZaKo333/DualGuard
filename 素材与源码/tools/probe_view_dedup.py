"""实测 `/ws/view` 出去的消息有多少是重复的（要连真服务、要有活跃会话）。

用法（先起靶子+客户端）：
    python tools\\probe_view_dedup.py --seconds 30

输出：总条数、每秒条数、**内容完全相同的相邻消息对**、去重率，
以及按 "type=frame 的消息里 seq 是否递增" 判断有没有漏帧。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
from pathlib import Path

import websockets

ROOT = Path(__file__).resolve().parents[1]
TOKEN_RE = re.compile(r'set\s+"?SHENYING_TOKEN=([^\s"]+)')
VOLATILE = ("seq", "t", "t_ms", "latency_ms", "model", "sid", "type")


def token() -> str:
    p = ROOT / "secrets.bat"
    if not p.exists():
        return "dev-token"
    m = TOKEN_RE.search(p.read_text(encoding="utf-8", errors="replace"))
    return m.group(1) if m else "dev-token"


def sig(obj: dict) -> str:
    def r(v):
        if isinstance(v, float):
            return round(v, 2)
        if isinstance(v, dict):
            return {k: r(x) for k, x in v.items() if k not in VOLATILE}
        if isinstance(v, (list, tuple)):
            return [r(x) for x in v]
        return v

    return json.dumps(r(obj), ensure_ascii=False, sort_keys=True, default=str)


async def run(seconds: float) -> int:
    tok = token()
    url = f"ws://127.0.0.1:8000/ws/view?token={tok}"
    frames: list[dict] = []
    other = {"hello": 0, "session": 0}
    print(f"连接 {url.replace(tok, '***')}")
    try:
        async with websockets.connect(url, max_size=None) as ws:
            t_end = asyncio.get_event_loop().time() + seconds
            while asyncio.get_event_loop().time() < t_end:
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=2.0)
                except asyncio.TimeoutError:
                    continue
                try:
                    obj = json.loads(raw)
                except ValueError:
                    continue
                tp = obj.get("type")
                if tp == "frame":
                    frames.append(obj)
                elif tp in other:
                    other[tp] += 1
    except Exception as e:  # noqa: BLE001
        print(f"[FAIL] 连不上：{type(e).__name__}: {e}")
        return 1

    total = len(frames)
    if not total:
        print("[XX] 一条 frame 都没收到——会话没在跑？")
        return 1

    sigs = [sig(f) for f in frames]
    dup_adj = sum(1 for i in range(1, total) if sigs[i] == sigs[i - 1])
    uniq = len(set(sigs))
    rate = total / seconds

    print()
    print(f"时长          {seconds:.0f}s")
    print(f"frame 条数    {total}（{rate:.2f}/s）")
    print(f"内容唯一      {uniq} 条（{uniq / total * 100:.1f}%）")
    print(f"相邻全同      {dup_adj} 对（{dup_adj / max(1, total - 1) * 100:.1f}%）")
    print(f"其他消息      hello={other['hello']} session={other['session']}")
    if total > 1:
        seqs = [f.get("seq") for f in frames if isinstance(f.get("seq"), int)]
        if len(seqs) > 1:
            jumps = sum(1 for a, b in zip(seqs, seqs[1:]) if b > a + 1)
            print(f"seq 跳变      {jumps} 处（去重压掉的那些帧）")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=30.0)
    args = ap.parse_args()
    return asyncio.run(run(args.seconds))


if __name__ == "__main__":
    raise SystemExit(main())
