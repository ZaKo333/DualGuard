# -*- coding: utf-8 -*-
"""enter/exit 二维网格：把"该选哪组阈值"从一句话变成一张可挑的表。

`propose_thresholds.py` 只扫了 `enter_p`（`exit_p` 固定 0.55）。但滞回带宽度
本身是个决策：`exit_p` 太贴近 `enter_p` 会在边界反复告警（掉下去就清零、
马上又够线），太远又会让告警拖尾。

本脚本对每个 (enter, exit) 组合，用与线上一致的规则回放：
    单模态 0.9 折 → EMA(α=0.35) → 连续 need_hits 批 ≥ enter 才告警；
    ema < exit 时命中清零；grade≥2 时 need_hits +1

输出四列硬指标 + 两个派生量：
    真人误报段(28) / R1 检出(11) / 首告警批次(均值) / 滞回带 / 余量

"最优"的判据（脚本里写死，免得每次都重新解释）：
  1. 真人误报段必须 = 0（安全第一，误报是产品死亡线）
  2. 在此前提下 R1 检出最多
  3. 同分时取"余量更大"（enter − 真人最高 EMA）——留出没见过的人的余量
  4. 再同分取滞回带更宽的那组（>=0.12，抗抖动）

用法：
  python tools\\threshold_grid.py
  python tools\\threshold_grid.py --enter 0.55 0.60 0.65 0.70 --exit 0.40 0.45 0.50 0.55
"""

from __future__ import annotations

import argparse
import statistics as st
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tools.propose_thresholds import (  # noqa: E402
    GEN_D_R1, SINGLE_FOLD, load_real, max_ema, replay, smooth3,
)


def evaluate(real: dict, real_s: dict, enter_p: float, exit_p: float) -> dict:
    if exit_p >= enter_p:
        return {}
    fa = sum(1 for seq in real.values() if replay(seq, enter_p, exit_p) is not None)
    fa_s = sum(1 for seq in real_s.values() if replay(seq, enter_p, exit_p) is not None)
    lat, det = [], 0
    for v in GEN_D_R1.values():
        hit = replay([(v, 0)] * 12, enter_p, exit_p)
        if hit is not None:
            det += 1
            lat.append(hit)
    margin = enter_p - max(max_ema(s) for s in real_s.values())
    return {
        "enter": enter_p, "exit": exit_p, "fa": fa, "fa_s": fa_s,
        "det": det, "lat": (st.mean(lat) if lat else None),
        "band": round(enter_p - exit_p, 3), "margin": margin,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--enter", nargs="*", type=float,
                    default=[0.55, 0.60, 0.65, 0.70, 0.75, 0.80])
    ap.add_argument("--exit", nargs="*", type=float,
                    default=[0.35, 0.40, 0.45, 0.50, 0.55])
    args = ap.parse_args()

    real = load_real()
    if not real:
        print("[FAIL] 读不到 L0-批次统计.csv")
        return 2
    real_s = {k: list(zip(smooth3([p for p, _ in v]), [g for _, g in v]))
              for k, v in real.items()}

    rows = []
    for ep in args.enter:
        for xp in args.exit:
            r = evaluate(real, real_s, ep, xp)
            if r:
                rows.append(r)

    print("回放口径：单模态×0.9 → EMA α=0.35 → 连续 3 批（grade≥2 需 4 批）≥ enter；"
          "ema<exit 清零")
    print("真人：7 人 28 段（3 批中位口径）；假：11 条 R1 拍屏 AI\n")
    print(f"{'enter':>6}{'exit':>6}{'误报段':>8}{'R1 检出':>9}{'首警批次':>9}"
          f"{'滞回带':>8}{'余量':>8}")
    print("-" * 56)
    for r in sorted(rows, key=lambda x: (-x["enter"], -x["exit"])):
        lat = f"{r['lat']:.1f}" if r["lat"] else "—"
        star = ""
        if r["fa_s"] == 0 and r["det"] >= 2:
            star = "  ←"
        print(f"{r['enter']:>6.2f}{r['exit']:>6.2f}{r['fa_s']:>8d}{r['det']:>9d}"
              f"{lat:>9}{r['band']:>8.2f}{r['margin']:>+8.3f}{star}")

    # ---- 按判据挑最优 ----
    ok = [r for r in rows if r["fa_s"] == 0 and r["fa"] == 0]
    print("\n判据：① 真人误报=0 ② R1 检出最多 ③ 余量更大 ④ 滞回带 ≥0.12")
    if not ok:
        print("  [无解] 所有组合都有真人误报 —— 先修退化判定/复核平滑，再谈阈值")
        return 1
    best = max(ok, key=lambda r: (r["det"], round(r["margin"], 3), r["band"]))
    wide = [r for r in ok if r["band"] >= 0.12] or ok
    best_wide = max(wide, key=lambda r: (r["det"], round(r["margin"], 3), r["band"]))

    for tag, r in (("检出优先", best), ("抗抖动优先", best_wide)):
        print(f"  {tag}: enter={r['enter']:.2f} exit={r['exit']:.2f} → "
              f"误报 {r['fa_s']}/28、检出 {r['det']}/11、"
              f"首警 {('%.1f' % r['lat']) if r['lat'] else '—'} 批、"
              f"余量 {r['margin']:+.3f}、滞回带 {r['band']:.2f}")

    cur = evaluate(real, real_s, 0.80, 0.55)
    if cur:
        print(f"\n现网对照：enter=0.80 exit=0.55 → 误报 {cur['fa_s']}/28、"
              f"检出 {cur['det']}/11、余量 {cur['margin']:+.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
