"""把"人间差异是模型抖动的几倍"变成一个正式口径的 CSV。

输入优先用 `统计\\L0-批次统计.csv`（逐帧→批，统计单元正确）；
没有它时退回 `结果\\baseline_l0.csv`（按轮，一轮一个分，粒度粗但方向一致）。

输出 `统计\\人内人间方差.csv`：
- 每个人：批数、p50 的 Q1/Q3/IQR、p75 的中位、最大；
- 全体：人间 IQR / 人内 IQR 的比值（≥2 倍就算"人间差异主导"，这时
  "一个全局阈值"必然在有人身上误报、在另一些人身上漏报）。
"""

from __future__ import annotations

import csv
import json
from collections import defaultdict
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
BASE = ROOT.parent / "鉴真基线测试"
STAT = BASE / "统计"
BATCH_CSV = STAT / "L0-批次统计.csv"
ROUND_CSV = BASE / "结果" / "baseline_l0.csv"


def read_rows(path: Path) -> tuple[list[dict], str]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    cols = list(rows[0].keys()) if rows else []
    # 选"非空最多"的分数列：baseline_l0.csv 里 p_fake_pipe 只有汇总行有值，
    # 逐轮行是空的；按列名硬选会只剩 7 个点，方差算出来是假的。
    candidates = [c for c in ("p75", "p_fake_pipe", "p_fake_raw") if c in cols]
    score_col = max(candidates, key=lambda c: sum(1 for r in rows if str(r.get(c, "")).strip() != "")) if candidates else ""
    person_col = "person" if "person" in cols else "sample"
    out = []
    for r in rows:
        v = str(r.get(score_col, "") or "").strip()
        if v == "":
            continue
        person = str(r.get(person_col, "") or "")
        if not person:
            continue
        # baseline_l0.csv 的 sample 形如 L0-real--01_office-p01.mp4 → 取 pNN
        if person.startswith("L0-") or person.endswith(".mp4"):
            person = person.replace(".mp4", "").rsplit("-", 1)[-1]
        out.append({"person": person, "score": float(v)})
    return out, score_col


def main() -> int:
    src, col = (BATCH_CSV, "p75") if BATCH_CSV.exists() else (ROUND_CSV, "")
    if not src.exists():
        print(f"[FAIL] 既没有 {BATCH_CSV.name} 也没有 {ROUND_CSV.name}")
        return 2
    rows, col = read_rows(src)
    if not rows:
        print("[FAIL] 没有可用的分数行")
        return 2

    by_person: dict[str, list[float]] = defaultdict(list)
    for r in rows:
        by_person[r["person"]].append(r["score"])

    medians = {p: float(np.median(v)) for p, v in by_person.items()}
    within = []
    for v in by_person.values():
        if len(v) >= 3:
            q1, q3 = np.percentile(v, [25, 75])
            within.append(float(q3 - q1))
    between_iqr = float(np.percentile(list(medians.values()), 75) - np.percentile(list(medians.values()), 25))
    within_med = float(np.median(within)) if within else float("nan")
    ratio = between_iqr / within_med if within_med and within_med > 1e-9 else float("nan")

    STAT.mkdir(parents=True, exist_ok=True)
    out = STAT / "人内人间方差.csv"
    with out.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["person", "n", "q1", "median", "q3", "iqr", "max", "source", "score_col"])
        for p in sorted(by_person):
            v = np.array(by_person[p], dtype=float)
            q1, q2, q3 = np.percentile(v, [25, 50, 75])
            w.writerow([p, len(v), round(float(q1), 4), round(float(q2), 4), round(float(q3), 4),
                        round(float(q3 - q1), 4), round(float(v.max()), 4), src.name, col])

    print(f"[OK] {out}")
    print(f"     来源 {src.name}（{col}）  人 {len(by_person)}  样本点 {len(rows)}")
    for p in sorted(by_person):
        v = np.array(by_person[p], dtype=float)
        print(f"     {p}: n={len(v):3d}  中位 {np.median(v):.3f}  IQR {np.percentile(v, 75) - np.percentile(v, 25):.3f}  max {v.max():.3f}")
    print(f"\n     人间 IQR {between_iqr:.3f} / 人内 IQR 中位 {within_med:.3f} = **{ratio:.1f} 倍**")
    if ratio >= 2:
        print("     结论：人间差异主导 → 单一全局阈值必然在有人身上误报、另一些人身上漏报；")
        print("           阈值必须按人/按档标定，或改用相对量（相对该人基线的偏移）。")
    else:
        print("     结论：人间差异不占主导 → 单一阈值可行，可继续走全局 DET。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
