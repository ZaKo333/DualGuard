"""会议链路真实音频在 tropa 上的分布（10 窗 × 4.04s → p50 / p95）。

回答 2号 12-09 10:25 的问题：`audio_ai_threshold: 1.01` 是不是该松开。

和 `calibrate_audio.py` 的区别：
  · 那边只扫 `视频\\L0`（办公近场），这边扫**会议域**（`视频\\B`：远场/中距/共享屏幕音轨）；
  · 那边每段均匀取 6 窗，这边按要求**总共随机取 10 窗**，一条一行，好核；
  · 判分路径完全一致（`windows_of` 的 voiced 判据、`_normalize_gain` 抬到 −6 dBFS、
    `RemoteAudioRecheck` 送 `/api/v1/detect/voice`），否则与 12-01 那次标定不可比。

用法：
    python 素材与源码\\tools\\probe_audio_meeting.py                 # 默认 B 组，10 窗
    python 素材与源码\\tools\\probe_audio_meeting.py --n 20 --dirs B L0
"""

from __future__ import annotations

import argparse
import csv
import json
import pathlib
import random
import sys

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parent.parent          # 素材与源码
WS = ROOT.parent
sys.path.insert(0, str(ROOT))

from server.core.audio_recheck import (  # noqa: E402
    MODEL_WINDOW_SAMPLES,
    SR,
    RemoteAudioRecheck,
    _normalize_gain,
    voiced_stats,
)
from tools.calibrate_audio import read_secrets, read_wav  # noqa: E402

VIDEO = WS / "鉴真基线测试" / "视频"
OUT_CSV = WS / "鉴真基线测试" / "统计" / "音频-会议域分布.csv"


def pct(v: list[float], q: float) -> float:
    return float(np.percentile(np.array(v), q)) if v else float("nan")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dirs", nargs="+", default=["B"], help="视频下的子目录（B=会议域，L0=办公近场）")
    ap.add_argument("--n", type=int, default=10, help="总共取几个窗（与 --per-clip 二选一）")
    ap.add_argument("--per-clip", type=int, default=0,
                    help="每条录音均匀取几窗（>0 时按录音分组，用于查\"是否是某条路径整体偏移\"）")
    ap.add_argument("--min-voiced", type=float, default=0.15)
    ap.add_argument("--url", default="http://127.0.0.1:20091")
    ap.add_argument("--seed", type=int, default=20261209)
    ap.add_argument("--out", default=str(OUT_CSV))
    args = ap.parse_args()

    key = read_secrets().get("SHENYING_RECHECK_KEY", "")
    if not key:
        print("[FAIL] 没找到 SHENYING_RECHECK_KEY（素材与源码\\secrets.bat）")
        return 2

    wavs: list[pathlib.Path] = []
    for d in args.dirs:
        wavs += sorted((VIDEO / d).glob("*.wav"))
    wavs = [w for w in wavs if "旧" not in str(w)]
    if not wavs:
        print(f"[FAIL] {VIDEO}\\{args.dirs} 下没有 wav")
        return 2

    # 每个文件先抽出所有"像在说话"的窗（不重叠、hop=半窗，避免同一句话进两次）
    pool: list[tuple[pathlib.Path, int, np.ndarray, float, float]] = []
    win, hop = MODEL_WINDOW_SAMPLES, MODEL_WINDOW_SAMPLES // 2
    for wav in wavs:
        try:
            pcm = read_wav(wav)
        except Exception as e:                       # noqa: BLE001
            print(f"[skip] {wav.name}: {e}")
            continue
        for start in range(0, max(0, pcm.size - win) + 1, hop):
            chunk = pcm[start:start + win]
            ratio, db = voiced_stats(chunk)
            if ratio >= args.min_voiced and db > -55.0:
                pool.append((wav, start, chunk, ratio, db))
    print(f"[pool] {len(wavs)} 条录音 → {len(pool)} 个可用窗")

    if args.per_clip > 0:
        # 按录音分组均匀取窗：查"是不是某条录音整体偏移"用这个
        by_clip: dict[pathlib.Path, list] = {}
        for item in sorted(pool, key=lambda r: (r[0], r[1])):
            by_clip.setdefault(item[0], []).append(item)
        picked = []
        for clip, items in by_clip.items():
            k = min(args.per_clip, len(items))
            idxs = sorted({round(i * (len(items) - 1) / max(1, k - 1)) for i in range(k)}) if k > 1 else [0]
            picked += [items[i] for i in idxs]
        print(f"[group] {len(by_clip)} 条录音 × 每段 {args.per_clip} 窗 → {len(picked)} 窗")
    else:
        if len(pool) < args.n:
            print(f"[warn] 可用窗只有 {len(pool)} 个，按全部打分")
        rng = random.Random(args.seed)
        picked = rng.sample(pool, min(args.n, len(pool)))

    backend = RemoteAudioRecheck(args.url, key=key, timeout_s=30.0)
    rows: list[dict] = []
    for wav, start, chunk, ratio, db in picked:
        norm = _normalize_gain(chunk)
        oc = backend.analyze(norm.tobytes(), SR)
        rows.append({
            "clip": wav.stem,
            "t0_s": round(start / SR, 2),
            "voiced": round(ratio, 3),
            "peak_dbfs": round(db, 1),
            "p_fake": "" if oc.p_fake is None else round(float(oc.p_fake), 4),
            "verdict": oc.verdict,
            "windows": oc.windows,
            "latency_ms": round(oc.latency_ms),
            "note": oc.note,
        })
        print(f"  {wav.stem:28s} @{start / SR:6.1f}s voiced={ratio:.2f} peak={db:6.1f} "
              f"→ p={oc.p_fake} {oc.verdict} {oc.latency_ms:.0f}ms", flush=True)

    valid = [float(r["p_fake"]) for r in rows if r["p_fake"] != ""]
    if not valid:
        print("[FAIL] 没有有效结论（上游没起 / key 不对）")
        return 1

    args_out = pathlib.Path(args.out)
    args_out.parent.mkdir(parents=True, exist_ok=True)
    with open(args_out, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    # 按录音分组（有 --per-clip 时最有意义）：判断是不是"某条路径整体偏移"
    by_clip: dict[str, list[float]] = {}
    for r in rows:
        if r["p_fake"] != "":
            by_clip.setdefault(r["clip"], []).append(float(r["p_fake"]))
    if len(by_clip) > 1:
        print("\n=== 按录音分组 ===")
        for clip, ps in by_clip.items():
            print(f"  {clip:30s} n={len(ps):2d} 中位 {pct(ps, 50):.4f}  "
                  f"min {min(ps):.4f} max {max(ps):.4f}")

    print("\n=== 会议域真人（tropa，n=%d）===" % len(valid))
    for q in (10, 50, 75, 90, 95, 99):
        print(f"  p{q:<3} {pct(valid, q):.4f}")
    print(f"  min  {min(valid):.4f}")
    print(f"  max  {max(valid):.4f}")
    hi = sum(1 for v in valid if v >= 0.5)
    print(f"  p≥0.5 的窗：{hi}/{len(valid)}（这几个窗 tropa 认成 AI）")
    print(f"\n当前 fusion.audio_ai_threshold = 1.01 → 本批触发 "
          f"{sum(1 for v in valid if v >= 1.01)}/{len(valid)} 次")
    print(f"若放到 0.90 → {sum(1 for v in valid if v >= 0.90)}/{len(valid)} 次；"
          f"放到 0.50 → {hi}/{len(valid)} 次")
    print(json.dumps({"n": len(valid), "p50": round(pct(valid, 50), 4),
                      "p95": round(pct(valid, 95), 4), "max": round(max(valid), 4),
                      "ge_0.5": hi}, ensure_ascii=False))
    print(f"明细 {args_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
