# -*- coding: utf-8 -*-
"""全量假样本跑分的汇总：去重、分模态（换脸 / 只换声）、与真人基线算 AUC 与工作点。

为什么单独一遍：
1. 目录里实际是 575 条，不是隔壁说的 247 条——先确认有没有重复文件，别把 AUC 虚高。
2. `E_只换声` / `RF` 的**脸是真的**，它们的低分是正确行为，混进人脸 AUC 会把结果拉向"模型很准"。
3. 阈值是按"段 p75"标定的，所以真人侧要用 `L0-批次统计.csv` 的批 p75（同为 8 帧一批）。
"""

from __future__ import annotations

import csv
import hashlib
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASE = ROOT.parent / "鉴真基线测试"
FAKE_CSV = BASE / "结果" / "假样本分布_全量.csv"
REAL_CSV = BASE / "统计" / "L0-批次统计.csv"
FAKE_DIR = BASE / "视频" / "AI视频"

VOICE_ONLY = {"E_只换声", "RF"}


def auc(pos: list[float], neg: list[float]) -> float:
    """P(假样本分 > 真人分)，并列按 0.5 计。"""
    if not pos or not neg:
        return float("nan")
    wins = 0.0
    for p in pos:
        for n in neg:
            wins += 1.0 if p > n else (0.5 if p == n else 0.0)
    return wins / (len(pos) * len(neg))


def dedup_fakes() -> tuple[int, int]:
    seen: dict[str, list[str]] = defaultdict(list)
    for p in FAKE_DIR.rglob("*.mp4"):
        h = hashlib.sha256()
        with p.open("rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        seen[h.hexdigest()].append(str(p.relative_to(FAKE_DIR)))
    dup = {k: v for k, v in seen.items() if len(v) > 1}
    print(f"磁盘上 {sum(len(v) for v in seen.values())} 个 mp4，唯一内容 {len(seen)} 份，重复组 {len(dup)}")
    for v in list(dup.values())[:5]:
        print("   重复：", " == ".join(v))
    return sum(len(v) for v in seen.values()), len(seen)


def main() -> None:
    total, uniq = dedup_fakes()

    with FAKE_CSV.open(encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    print(f"\n跑分结果 {len(rows)} 条（每条 8 帧）")

    face = [r for r in rows if r["tool"] not in VOICE_ONLY]
    voice = [r for r in rows if r["tool"] in VOICE_ONLY]
    print(f"换脸类 {len(face)} 条 / 只换声 {len(voice)} 条")

    with REAL_CSV.open(encoding="utf-8-sig") as f:
        real_rows = [r for r in csv.DictReader(f) if r.get("p75")]
    real = [float(r["p75"]) for r in real_rows]
    print(f"真人批次 {len(real)} 个（p75 中位 {sorted(real)[len(real)//2]:.3f}）")

    fake_p75 = [float(r["p75"]) for r in face]
    print(f"\n换脸类 p75 中位 {sorted(fake_p75)[len(fake_p75)//2]:.3f}")
    print(f"AUC(换脸 vs 真人批次) = {auc(fake_p75, real):.4f}")

    # 按真人分布定工作点：FPR 取 1% / 0.5% / 0%
    sr = sorted(real)
    for label, fpr in (("FPR 1%", 0.01), ("FPR 0.5%", 0.005), ("FPR 0%", 0.0)):
        if fpr == 0.0:
            thr = sr[-1] + 1e-9
        else:
            idx = max(0, int(len(sr) * (1 - fpr)) - 1)
            thr = sr[min(idx, len(sr) - 1)]
        hit = sum(1 for v in fake_p75 if v > thr)
        print(f"  阈值 {thr:.3f}（{label}）→ 换脸检出 {hit}/{len(fake_p75)} = {hit/len(fake_p75):.1%}")

    print("\n按工具（换脸类，p75）：")
    by_tool: dict[str, list[float]] = defaultdict(list)
    for r in face:
        by_tool[r["tool"]].append(float(r["p75"]))
    for tool in sorted(by_tool, key=lambda t: -sorted(by_tool[t])[len(by_tool[t]) // 2]):
        v = sorted(by_tool[tool])
        lo = sum(1 for x in v if x <= 0.55)
        print(f"  {tool:<12} n={len(v):>2} 中位 {v[len(v)//2]:.3f} 区间 {v[0]:.3f}~{v[-1]:.3f}  "
              f"低于 0.55 的 {lo}/{len(v)}")

    if voice:
        vp = sorted(float(r["p75"]) for r in voice)
        print(f"\n只换声（脸是真人的，低分才正确）：n={len(vp)} 中位 {vp[len(vp)//2]:.3f} "
              f"区间 {vp[0]:.3f}~{vp[-1]:.3f}；高于 0.70 的 {sum(1 for x in vp if x > 0.70)}/{len(vp)}（这些会被误报成换脸）")


if __name__ == "__main__":
    main()
