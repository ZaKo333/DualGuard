# -*- coding: utf-8 -*-
"""用已有数据给融合阈值出提案：真人误报 vs 拍屏 AI 检出，两边一起看。

数据来源
--------
* 真人：`鉴真基线测试/统计/L0-批次统计.csv`（7 人 28 段 392 批，每批是 8 帧调用的 p75）
* 拍屏 AI：`probe_gend_r1.py` 实测的 11 条 R1 整段 p75（值写死在 GEN_D_R1 里，可重跑复现）

回放规则**必须与线上一致**（`server/core/fusion.py`）：
  单模态 0.9 折 → EMA(alpha=0.35) → 连续 need_hits 批 ≥ enter_p 才告警，
  其中 `grade>=2` 时 need_hits +1。生产链路还有"批内 p75 + 跨 3 批中位数"，
  这里同时给"原始批"和"3 批中位"两种口径，好看出平滑带来的代价。
"""
from __future__ import annotations

import csv
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

ALPHA = 0.35
SINGLE_FOLD = 0.9
ENTER_HITS = 3

# probe_gend_r1.py 的输出（2026-12-01 15:19，v2.1 档案 20091，8 帧/条，p75）
GEN_D_R1 = {
    "0eb5c251": 0.7389, "15b10033": 0.8172, "2dd40443": 0.5042, "42715b40": 0.1697,
    "6a9cb6e0": 0.2823, "6f36786b": 0.5314, "7316457d": 0.5070, "9e739a66": 0.2484,
    "d498f152": 0.4660, "d8821115": 0.2903, "fdf01e04": 0.4420,
}


def load_real() -> dict[str, list[tuple[float, int]]]:
    """{unit: [(批 p75, grade), ...]} 按批序。"""
    path = ROOT.parent / "鉴真基线测试" / "统计" / "L0-批次统计.csv"
    out: dict[str, list[tuple[float, int]]] = defaultdict(list)
    with path.open(encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            try:
                out[row["unit"]].append((float(row["p75"]), int(row["grade_smooth"])))
            except (KeyError, ValueError):
                continue
    return {k: v for k, v in out.items() if v}


def smooth3(vals: list[float]) -> list[float]:
    out = []
    for i in range(len(vals)):
        win = vals[max(0, i - 2):i + 1]
        out.append(float(st.median(win)))
    return out


def replay(seq: list[tuple[float, int]], enter_p: float, exit_p: float = 0.55) -> int | None:
    """返回第几批触发告警（1 基），没触发返回 None。"""
    ema = 0.0
    hits = 0
    for i, (p, grade) in enumerate(seq, start=1):
        v = SINGLE_FOLD * p
        ema = ALPHA * v + (1 - ALPHA) * ema
        need = ENTER_HITS + (1 if grade >= 2 else 0)
        if ema >= enter_p:
            hits += 1
            if hits >= need:
                return i
        elif ema < exit_p:
            hits = 0
    return None


def max_ema(seq: list[tuple[float, int]]) -> float:
    """这条序列上 EMA 能到多高——用来算"离阈值还有多少余量"。"""
    ema = 0.0
    top = 0.0
    for p, _ in seq:
        ema = ALPHA * (SINGLE_FOLD * p) + (1 - ALPHA) * ema
        top = max(top, ema)
    return top


def main() -> int:
    real = load_real()
    real_s = {k: list(zip(smooth3([p for p, _ in v]), [g for _, g in v])) for k, v in real.items()}
    cands = [0.55, 0.60, 0.65, 0.70, 0.75, 0.80, 0.85, 0.90]

    print("真人口径：7 人 28 段；'误报段' = 该段跑出告警，'最快出警' = 触发时用了几批\n")
    print(f"{'enter_p':>8}{'误报段(原始批)':>16}{'误报段(3批中位)':>18}"
          f"{'R1 检出(11)':>14}{'备注':>10}")
    rows = []
    for ep in cands:
        fa_raw = sum(1 for seq in real.values() if replay(seq, ep) is not None)
        fa_sm = sum(1 for seq in real_s.values() if replay(seq, ep) is not None)
        det = sum(1 for v in GEN_D_R1.values()
                  if replay([(v, 0)] * 12, ep) is not None)
        rows.append((ep, fa_raw, fa_sm, det))
        note = "现网" if abs(ep - 0.80) < 1e-9 else ""
        print(f"{ep:>8.2f}{fa_raw:>16d}{fa_sm:>18d}{det:>14d}{note:>10}")

    print("\n补充：真人侧最坏那条（批 p75 最高的段）在平滑前后的分布")
    worst = max(real_s.items(), key=lambda kv: max(p for p, _ in kv[1]))
    ps = [p for p, _ in worst[1]]
    print(f"  {worst[0]}: 3 批中位后 max={max(ps):.4f}  中位={st.median(ps):.4f}  批数={len(ps)}")
    print("  （× 0.9 单模态折后上限 = %.4f）" % (max(ps) * SINGLE_FOLD))

    print("\n真人侧 EMA 上限（最能顶到多高，用来算余量）")
    tops = sorted(((max_ema(seq), k) for k, seq in real_s.items()), reverse=True)[:3]
    for v, k in tops:
        print(f"  {k:<22} EMA 峰值 {v:.4f}")
    worst_top = tops[0][0]
    print(f"  → 真人最高 {worst_top:.4f}；取 enter_p=0.60 时余量 {0.60 - worst_top:.4f}")

    print("\n建议")
    best = [r for r in rows if r[2] == 0]
    if best:
        print(f"  取值 <= {max(r[0] for r in best):.2f} 时，3 批中位口径下 28 段真人 0 误报；")
        print(f"  其中 enter_p={best[-1][0]:.2f} 的 R1 检出 = {best[-1][3]}/11")
    else:
        print("  所有候选都有真人误报，说明平滑后的分布仍偏高，需要先修退化判定")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
