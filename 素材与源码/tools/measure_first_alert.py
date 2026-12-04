"""量"首警"用时：从会话第一帧到 fused.level 首次变成 high。

用途：T6（recheck.interval_s 8→3）前后各跑一次，比首警耗时。
数据源走 `/ws/view`（只读镜像），因为 `/api/sessions` 不含 fused/level 字段。

用法：
    python tools\\measure_first_alert.py            # 最多等 90 秒
    python tools\\measure_first_alert.py --max 120
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time
from pathlib import Path

import websockets

ROOT = Path(__file__).resolve().parents[1]


def token() -> str:
    txt = (ROOT / "secrets.bat").read_text(encoding="gbk", errors="ignore")
    m = re.search(r'set\s+"?SHENYING_TOKEN=([^\s"]+)', txt)
    if not m:
        raise SystemExit("secrets.bat 里没有 SHENYING_TOKEN")
    return m.group(1)


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--max", type=float, default=90.0, help="最长等待秒数")
    ap.add_argument("--url", default="ws://127.0.0.1:8000/ws/view")
    args = ap.parse_args()

    url = f"{args.url}?token={token()}"
    t0: float | None = None
    first_grey: float | None = None
    first_high: float | None = None
    last_level: str | None = None
    frames = 0
    peaks: list[float] = []

    try:
        async with websockets.connect(url, open_timeout=5) as ws:
            print(f"[measure] 连上 {args.url}，等会话帧…", flush=True)
            deadline = time.monotonic() + args.max
            while time.monotonic() < deadline:
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=2.0)
                except asyncio.TimeoutError:
                    continue
                try:
                    msg = json.loads(raw)
                except Exception:
                    continue
                if msg.get("type") != "frame":
                    continue
                frames += 1
                now = time.monotonic()
                if t0 is None:
                    t0 = now
                    print("[measure] 收到第一帧，开始计时", flush=True)

                fused = msg.get("fused") or {}
                level = fused.get("level")
                p = fused.get("p")
                if isinstance(p, (int, float)):
                    peaks.append(float(p))
                el = now - t0
                if level != last_level:
                    print(
                        f"[measure] t={el:5.1f}s level={level!r} p={p} "
                        f"face_p={(msg.get('face') or {}).get('p_fake')}",
                        flush=True,
                    )
                    last_level = level
                    if level == "grey" and first_grey is None:
                        first_grey = el
                    if level == "high" and first_high is None:
                        first_high = el
                        break
    except OSError as exc:
        print(f"[measure] 连不上：{exc}", flush=True)
        return 2

    print("\n== 结果 ==")
    print(f"  帧数          {frames}")
    if first_high is not None:
        print(f"  首警(high)    {first_high:.1f}s")
    else:
        print("  首警(high)    未触发")
    print(f"  首次灰区      {'—' if first_grey is None else f'{first_grey:.1f}s'}")
    if peaks:
        print(f"  fused p 最高  {max(peaks):.2f}")
    return 0 if first_high is not None else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
