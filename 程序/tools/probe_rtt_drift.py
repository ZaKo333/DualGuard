"""被动观测真机会话的复核时延走势 —— 只读 /api/sessions，不给上游加任何负载。

背景：2026-12-09 16:35 读了一次线上会话，`recheck.latency_p50_ms=5773`、`dropped=9/35`，
需要判断这是"在抖"还是"还在往上爬"。给上游加压会污染读数，所以这里只旁听服务端自己的统计。

每 `--every` 秒读一次，记 CSV：
    t_s, sids, face_frames, patch_px_median, runs, ok, dropped, rtt_p50_ms,
    audio_runs, audio_p50_ms, degraded_ratio, first_alarm_ms, state

用法：
    python tools\probe_rtt_drift.py --minutes 10 --every 20
"""

from __future__ import annotations

import argparse
import csv
import json
import time
import urllib.request
from pathlib import Path

WS = Path(__file__).resolve().parents[2]
OUT = WS / "鉴真基线测试" / "结果" / "验收"
BASE = "http://127.0.0.1:8000"
TOKEN = "dev-token"


def get(path: str) -> dict:
    req = urllib.request.Request(BASE + path, headers={"X-API-Key": TOKEN})
    with urllib.request.urlopen(req, timeout=8) as r:
        return json.loads(r.read().decode("utf-8"))


def face_session(d: dict) -> dict | None:
    live = d.get("live") or []
    cands = [s for s in live if (s.get("face_frames") or 0) > 0]
    if not cands:
        return None
    return max(cands, key=lambda s: s.get("face_frames") or 0)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=10.0)
    ap.add_argument("--every", type=float, default=20.0)
    ap.add_argument("--out", default=str(OUT / "rtt-drift.csv"))
    args = ap.parse_args()

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    cols = ["t_s", "uptime_s", "sid", "face_frames", "patch_px_median", "runs", "ok", "dropped",
            "rtt_p50_ms", "audio_runs", "audio_p50_ms", "degraded_ratio", "first_alarm_ms", "state"]
    t0 = time.perf_counter()
    rows: list[dict] = []
    with out.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        while time.perf_counter() - t0 < args.minutes * 60:
            ts = round(time.perf_counter() - t0, 1)
            try:
                s = face_session(get("/api/sessions"))
            except Exception as exc:  # noqa: BLE001
                print(f"[{ts:6.1f}s] 读取失败 {type(exc).__name__}", flush=True)
                time.sleep(args.every)
                continue
            if s is None:
                print(f"[{ts:6.1f}s] 没有画面会话（采集端停了？）", flush=True)
                time.sleep(args.every)
                continue
            rc = s.get("recheck") or {}
            ar = s.get("audio_recheck") or {}
            try:
                up = get("/healthz").get("uptime_s")
            except Exception:  # noqa: BLE001
                up = None
            row = dict(t_s=ts, uptime_s=up, sid=s.get("sid"), face_frames=s.get("face_frames"),
                       patch_px_median=s.get("patch_px_median"),
                       runs=rc.get("runs"), ok=rc.get("ok"), dropped=rc.get("dropped"),
                       rtt_p50_ms=rc.get("latency_p50_ms"),
                       audio_runs=ar.get("runs"), audio_p50_ms=ar.get("p50_ms"),
                       degraded_ratio=s.get("degraded_ratio"),
                       first_alarm_ms=s.get("first_alarm_ms"), state=s.get("state"))
            rows.append(row)
            w.writerow(row)
            f.flush()
            print(f"[{ts:6.1f}s] frames={row['face_frames']:<5} px={row['patch_px_median']:<5} "
                  f"runs={row['runs']:<3} dropped={row['dropped']:<3} rtt_p50={row['rtt_p50_ms']} ms", flush=True)
            time.sleep(args.every)

    vals = [r["rtt_p50_ms"] for r in rows if isinstance(r["rtt_p50_ms"], (int, float))]
    if len(vals) >= 3:
        half = len(vals) // 2
        first = sum(vals[:half]) / half
        last = sum(vals[half:]) / (len(vals) - half)
        print(f"\n样本 {len(vals)} 个：前段均值 {first:.0f} ms → 后段均值 {last:.0f} ms "
              f"（{'在涨' if last > first * 1.15 else '在降' if last < first * 0.87 else '基本平'}），"
              f"min {min(vals):.0f} / max {max(vals):.0f}")
    print(f"明细 {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
