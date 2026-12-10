"""按类别算检测指标：换脸 / 只换声 / 纯生成人像，各自单独一栏。

为什么必须分类别报：把"只换声"（脸是真的）和"纯生成人像"混进人脸 AUC，
前者的假分本来就该低、后者的分数根本不是同一个分布，混算出来的数字
看着漂亮、遇到真实攻击时全漏。隔壁也同意这条，本脚本把口径固定下来。

负样本用 L0 真人（7 人 28 段，批级 p75）；正样本按类别分：
  - 换脸      ：假样本分布_全量.csv 里除 E_只换声 / RF 以外
  - 只换声    ：E_只换声 / RF（脸是真的，低分才对，不进主表）
  - 纯生成人像：库样本-GenD.csv（CC0 文生图人像）

用法：
  python tools/eval_categories.py                 # 打印 + 写 CSV
  python tools/eval_categories.py --json          # 只打一行 JSON，便于脚本调用
"""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT.parent / "鉴真基线测试"
FAKE_CSV = BASE / "结果" / "假样本分布_全量.csv"
LIB_CSV = BASE / "结果" / "库样本-GenD.csv"
REAL_CSV = BASE / "统计" / "L0-批次统计.csv"
OUT_CSV = BASE / "结果" / "分类评测.csv"

VOICE_ONLY = {"E_只换声", "RF"}


def _f(v) -> float | None:
    try:
        if v is None or str(v).strip() == "":
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def auc(pos: list[float], neg: list[float]) -> float:
    """P(假分 > 真分)，并列算 0.5。"""
    if not pos or not neg:
        return float("nan")
    n = len(pos) * len(neg)
    s = 0.0
    for p in pos:
        for q in neg:
            s += 1.0 if p > q else (0.5 if p == q else 0.0)
    return s / n


def recall_at(threshold: float, pos: list[float]) -> tuple[int, int]:
    hit = sum(1 for p in pos if p >= threshold)
    return hit, len(pos)


def quantile(vals: list[float], q: float) -> float:
    if not vals:
        return float("nan")
    a = sorted(vals)
    k = (len(a) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(a) - 1)
    return a[lo] + (a[hi] - a[lo]) * (k - lo)


def load_real() -> list[float]:
    out: list[float] = []
    with REAL_CSV.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            v = _f(row.get("p75"))
            if v is not None:
                out.append(v)
    return out


def load_fake() -> dict[str, list[float]]:
    """tool -> 每条样本的 p75（一条一个数，避免同一段的多帧被重复计数）。"""
    per_tool: dict[str, list[float]] = {}
    with FAKE_CSV.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            v = _f(row.get("p75"))
            if v is None:
                continue
            per_tool.setdefault((row.get("tool") or "?").strip(), []).append(v)
    return per_tool


def load_lib() -> list[float]:
    out: list[float] = []
    if not LIB_CSV.exists():
        return out
    with LIB_CSV.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            v = _f(row.get("p75"))
            if v is not None:
                out.append(v)
    return out


def report(name: str, pos: list[float], real: list[float],
           fps: tuple[float, ...] = (0.01, 0.005, 0.0)) -> dict:
    a = auc(pos, real)
    row = {
        "category": name,
        "n": len(pos),
        "median": round(quantile(pos, 0.50), 4) if pos else None,
        "max": round(max(pos), 4) if pos else None,
        "auc_vs_real": round(a, 4) if a == a else None,
        "real_median": round(quantile(real, 0.50), 4),
    }
    for f in fps:
        # 取真人分布上分位点当阈值（等同"误报率 ≤ f"）
        thr = quantile(real, 1.0 - f) if f > 0 else max(real)
        hit, n = recall_at(thr, pos)
        key = f"recall@fpr{f * 100:g}%"
        row[key] = f"{hit}/{n} ({hit / n * 100:.1f}%)" if n else "-"
        row[key + "_thr"] = round(thr, 4)
    return row


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    real = load_real()
    if not real:
        print(f"[错误] 读不到真人分布：{REAL_CSV}")
        return 2
    per_tool = load_fake()
    lib = load_lib()

    face_fake: list[float] = []
    voice_only: list[float] = []
    for tool, vals in per_tool.items():
        (voice_only if tool in VOICE_ONLY else face_fake).extend(vals)

    rows = [
        report("换脸类（人脸轴主表）", face_fake, real),
        report("只换声（脸真，不进主表）", voice_only, real),
    ]
    if lib:
        rows.append(report("纯生成人像（CC0 库，thumb）", lib, real))
    else:
        rows.append({"category": "纯生成人像（CC0 库，thumb）", "n": 0,
                     "note": f"缺 {LIB_CSV.name}，先跑 tools/probe_library.py"})

    if args.json:
        print(json.dumps(rows, ensure_ascii=False))
        return 0

    print(f"真人负样本：{len(real)} 批，中位 {quantile(real, 0.5):.4f}，"
          f"p99 {quantile(real, 0.99):.4f}，最大 {max(real):.4f}\n")
    cols = ["category", "n", "median", "max", "auc_vs_real",
            "recall@fpr1%", "recall@fpr0.5%", "recall@fpr0%"]
    w = [max(len(c), 10) for c in cols]
    print("| " + " | ".join(c.ljust(x) for c, x in zip(cols, w)) + " |")
    print("|" + "|".join("-" * (x + 2) for x in w) + "|")
    for r in rows:
        cells = []
        for c in cols:
            v = r.get(c)
            cells.append(("-" if v is None else str(v)).ljust(w[cols.index(c)]))
        print("| " + " | ".join(cells) + " |")

    OUT_CSV.parent.mkdir(parents=True, exist_ok=True)
    keys = sorted({k for r in rows for k in r})
    with OUT_CSV.open("w", encoding="utf-8-sig", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=keys)
        wr.writeheader()
        wr.writerows(rows)
    print(f"\n[写出] {OUT_CSV}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
