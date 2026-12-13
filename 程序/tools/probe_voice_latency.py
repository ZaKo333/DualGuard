"""voice 端点的延迟分位（2号 12-12 21:45 分工第 3 项）。

固定同一段 4.04 秒语音、连续打 20 次，记两头的时间：
    wall_ms       —— 我这边发到收完（含网络/编解码，接近服务端看到的耗时）
    total_elapsed —— 上游自己报的处理耗时
产物：鉴真基线测试/结果/验收/voice-latency-20.json

用法：python 程序/tools/probe_voice_latency.py --n 20
"""

from __future__ import annotations

import argparse
import base64
import json
import sys
import time
import urllib.request
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "程序"))

from server.core.audio_recheck import MODEL_WINDOW_SAMPLES, SR, _normalize_gain, wav_bytes  # noqa: E402
from probe_audio_sentence_scan import OUT, api_key, load16  # noqa: E402

AI_WAV = ROOT / "_qa" / "demo" / "合成声-领导转账.wav"


def one(url: str, key: str, pcm: np.ndarray, timeout: float = 30.0) -> tuple[float, dict]:
    body = json.dumps({"audio": base64.b64encode(wav_bytes(pcm, SR)).decode("ascii")}).encode()
    req = urllib.request.Request(url + "/api/v1/detect/voice", data=body, method="POST",
                                headers={"Content-Type": "application/json"})
    if key:
        req.add_header("X-API-Key", key)
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = json.loads(resp.read().decode("utf-8", "replace"))
    wall = (time.perf_counter() - t0) * 1000
    data = raw.get("data") or raw
    return wall, {
        "total_elapsed": float(data.get("total_elapsed_ms") or 0),
        "verdict": str(data.get("final_verdict") or ""),
        "windows": int((data.get("audio") or {}).get("usable_windows") or 0),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:20091")
    ap.add_argument("--n", type=int, default=20)
    args = ap.parse_args()

    key = api_key()
    x = load16(AI_WAV)
    pcm = _normalize_gain(x[:MODEL_WINDOW_SAMPLES])

    walls, els, rows = [], [], []
    for i in range(args.n):
        try:
            wall, r = one(args.url, key, pcm)
            walls.append(wall)
            els.append(r["total_elapsed"])
            rows.append({"i": i + 1, "wall_ms": round(wall, 1), **r})
            print(f"  #{i+1:>2} wall={wall:7.0f}ms upstream={r['total_elapsed']:7.0f}ms "
                  f"{r['verdict']} win={r['windows']}", flush=True)
        except Exception as exc:  # noqa: BLE001
            rows.append({"i": i + 1, "error": f"{type(exc).__name__}: {exc}"})
            print(f"  #{i+1:>2} FAIL {type(exc).__name__}: {exc}", flush=True)
        time.sleep(0.3)

    def q(v: list[float], p: float) -> float | None:
        return None if not v else round(float(np.percentile(v, p)), 1)

    out = {
        "n": len(walls), "url": args.url,
        "wall_ms": {"p50": q(walls, 50), "p90": q(walls, 90), "max": max(walls) if walls else None,
                    "min": min(walls) if walls else None},
        "upstream_ms": {"p50": q(els, 50), "p90": q(els, 90), "max": max(els) if els else None},
        "rows": rows,
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "voice-latency-20.json").write_text(json.dumps(out, ensure_ascii=False, indent=2),
                                              encoding="utf-8")
    print(f"\n[wall]     p50={out['wall_ms']['p50']} p90={out['wall_ms']['p90']} "
          f"max={out['wall_ms']['max']} min={out['wall_ms']['min']}")
    print(f"[upstream] p50={out['upstream_ms']['p50']} p90={out['upstream_ms']['p90']} "
          f"max={out['upstream_ms']['max']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
