"""跑一段长会话，采样 `/api/sessions` 里的复核统计，看 `slow` / `dropped` 的真实分布。

用法（另开一个窗口，客户端要已经在跑）：
    python tools\\watch_slow.py --minutes 10
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOKEN_RE = re.compile(r'set\s+"?SHENYING_TOKEN=([^\s"]+)')


def token() -> str:
    p = ROOT / "secrets.bat"
    if not p.exists():
        return ""
    m = TOKEN_RE.search(p.read_text(encoding="utf-8", errors="replace"))
    return m.group(1) if m else ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=10.0)
    ap.add_argument("--every", type=float, default=20.0)
    ap.add_argument("--out", default="out/slow_watch.csv")
    args = ap.parse_args()

    tok = token()
    out = ROOT / args.out
    out.parent.mkdir(exist_ok=True)
    cols = ["t_s", "face_fps", "frames", "runs", "ok", "invalid", "slow",
            "dropped", "dropped_stale", "latency_p50_ms"]
    t0 = time.time()
    rows: list[dict] = []
    with out.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        while time.time() - t0 < args.minutes * 60:
            time.sleep(args.every)
            try:
                req = urllib.request.Request("http://127.0.0.1:8000/api/sessions")
                if tok:
                    req.add_header("X-API-Key", tok)
                with urllib.request.urlopen(req, timeout=5) as r:
                    live = json.loads(r.read().decode("utf-8")).get("live") or []
            except Exception as e:  # noqa: BLE001
                print(f"  {time.time() - t0:5.0f}s 读失败 {type(e).__name__}", flush=True)
                continue
            if not live:
                print(f"  {time.time() - t0:5.0f}s 没有活会话", flush=True)
                continue
            s = live[0]
            rk = s.get("recheck") or {}
            row = {
                "t_s": round(time.time() - t0),
                "face_fps": round(s.get("face_fps") or 0, 1),
                "frames": s.get("face_frames"),
                "runs": rk.get("runs"),
                "ok": rk.get("ok"),
                "invalid": rk.get("invalid"),
                "slow": rk.get("slow"),
                "dropped": rk.get("dropped"),
                "dropped_stale": rk.get("dropped_stale"),
                "latency_p50_ms": rk.get("latency_p50_ms"),
            }
            rows.append(row)
            w.writerow(row)
            f.flush()
            print(f"  {row['t_s']:5}s  fps={row['face_fps']:>5}  runs={row['runs']:>3} "
                  f"ok={row['ok']:>3} invalid={row['invalid']:>3} slow={row['slow']:>3} "
                  f"drop={row['dropped']:>2} stale={row['dropped_stale']:>2} "
                  f"p50={row['latency_p50_ms']}", flush=True)

    print("-" * 70, flush=True)
    if not rows:
        print("[FAIL] 一次都没读到会话", flush=True)
        return 1
    last = rows[-1]
    runs = last["runs"] or 0
    slow = last["slow"] or 0
    print(f"总轮次 {runs} / 成功 {last['ok']} / invalid {last['invalid']} / "
          f"slow {slow}（{(slow / runs if runs else 0):.0%}）/ "
          f"dropped {last['dropped']} / 作废 {last['dropped_stale']}", flush=True)
    lat = [r["latency_p50_ms"] for r in rows if r["latency_p50_ms"]]
    if lat:
        print(f"复核 p50 采样：min {min(lat):.0f}ms / max {max(lat):.0f}ms / "
              f"末次 {lat[-1]:.0f}ms", flush=True)
    fps = [r["face_fps"] for r in rows if r["face_fps"]]
    if fps:
        print(f"face_fps：min {min(fps):.1f} / max {max(fps):.1f}", flush=True)
    print(f"明细：{args.out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
