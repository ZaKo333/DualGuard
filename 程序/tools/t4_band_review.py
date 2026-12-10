"""T4：200–300px 档阈值复核 —— 先把"这一档到底有没有人落进来"数清楚。

三个数据源：
1. `out\\svc_ours*.log` 里的 `[generated] … patch_px=` —— 真机上真实出现过的补丁尺寸
2. `鉴真基线测试\\结果\\整脸生成-判定头.csv` —— 生成侧（246 条）
3. `鉴真基线测试\\结果\\真机帧-真人200条.csv` —— 真人侧（真机链路）
4. `out\\band_real.csv` —— probe_band_real 抽出来的"真人落在 200-300 档"的帧
"""

from __future__ import annotations

import csv
import json
import re
import statistics as st
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RES = ROOT.parent / "鉴真基线测试" / "结果"

GEN_RE = re.compile(r"\[generated\] .*?score=(-?\d+\.\d+) .*?patch_px=(\d+)")


def q(xs: list[float], p: float) -> float:
    if not xs:
        return float("nan")
    xs = sorted(xs)
    k = max(0, min(len(xs) - 1, int(round((len(xs) - 1) * p))))
    return xs[k]


def band_stats(name: str, patches: list[int], scores: list[float], lo: int, hi: int) -> None:
    sel = [(p, s) for p, s in zip(patches, scores) if lo <= p < hi]
    if not sel:
        print(f"  {name:14s} 200–300 档：**0 条**")
        return
    ss = [s for _, s in sel]
    print(f"  {name:14s} 200–300 档：{len(sel):4d} 条  "
          f"min {min(ss):+.2f} / 中位 {st.median(ss):+.2f} / max {max(ss):+.2f}")


def logistic_hist(name: str, patches: list[int]) -> None:
    buckets = {"<200": 0, "200–300": 0, "300–400": 0, ">=400": 0}
    for p in patches:
        if p < 200:
            buckets["<200"] += 1
        elif p < 300:
            buckets["200–300"] += 1
        elif p < 400:
            buckets["300–400"] += 1
        else:
            buckets[">=400"] += 1
    total = max(1, len(patches))
    parts = "  ".join(f"{k}: {v}（{v / total * 100:.0f}%）" for k, v in buckets.items())
    print(f"  {name:14s} n={len(patches):4d}  {parts}")


def main() -> int:
    print("T4 · 200–300px 档复核")
    print("=" * 78)

    print("\n[1] 真机日志里真实出现过的补丁尺寸")
    px: list[int] = []
    sc: list[float] = []
    for f in sorted((ROOT / "out").glob("svc_ours*.log")):
        txt = f.read_text(encoding="utf-8", errors="replace")
        for m in GEN_RE.finditer(txt):
            sc.append(float(m.group(1)))
            px.append(int(m.group(2)))
    if px:
        print(f"  样本 {len(px)} 条，min {min(px)} / 中位 {st.median(px):.0f} / max {max(px)}")
        logistic_hist("真机实测", px)
        band_stats("真机实测", px, sc, 200, 300)
    else:
        print("  （日志里还没有 [generated] 行）")

    print("\n[2] 生成侧（整脸生成-判定头.csv）")
    p2, s2 = [], []
    f2 = RES / "整脸生成-判定头.csv"
    if f2.exists():
        with f2.open(encoding="utf-8-sig", newline="") as fh:
            rows = list(csv.DictReader(fh))
        for r in rows:
            try:
                p2.append(int(float(r.get("patch_px") or 0)))
                v = r.get("score")
                s2.append(float(v) if v not in (None, "") else float("nan"))
            except ValueError:
                continue
        ok = [(p, s) for p, s in zip(p2, s2) if p and s == s]
        print(f"  可解析 {len(ok)} 条")
        logistic_hist("生成", [p for p, _ in ok])
        band_stats("生成", [p for p, _ in ok], [s for _, s in ok], 200, 300)
        band_stats("生成", [p for p, _ in ok], [s for _, s in ok], 300, 400)
    else:
        print("  （缺文件）")

    print("\n[3] 真人侧（真机帧-真人200条.csv）")
    p3, s3 = [], []
    f3 = RES / "真机帧-真人200条.csv"
    if f3.exists():
        with f3.open(encoding="utf-8-sig", newline="") as fh:
            rows = list(csv.DictReader(fh))
        for r in rows:
            try:
                p3.append(int(float(r.get("patch_px") or 0)))
                v = r.get("score")
                s3.append(float(v) if v not in (None, "") else float("nan"))
            except ValueError:
                continue
        ok = [(p, s) for p, s in zip(p3, s3) if p and s == s]
        print(f"  可解析 {len(ok)} 条")
        logistic_hist("真人", [p for p, _ in ok])
        band_stats("真人", [p for p, _ in ok], [s for _, s in ok], 200, 300)
    else:
        print("  （缺文件）")

    print("\n[4] probe_band_real 抽出的真人 200–300 帧（out\\band_real.csv）")
    f4 = ROOT / "out" / "band_real.csv"
    if f4.exists():
        with f4.open(encoding="utf-8-sig", newline="") as fh:
            rows = list(csv.DictReader(fh))
        ss = [float(r["score"]) for r in rows if r.get("score") not in (None, "")]
        pps = [int(float(r["patch_px"])) for r in rows if r.get("patch_px")]
        print(f"  {len(ss)} 帧，补丁 {min(pps)}~{max(pps)}px")
        print(f"  min {min(ss):+.2f} / p90 {q(ss, 0.90):+.2f} / p99 {q(ss, 0.99):+.2f} / "
              f"max {max(ss):+.2f}")
        for thr in (3.83, 4.0, 4.4, 4.6, 5.0):
            print(f"    阈值 {thr:+.2f} → 真人误报 {sum(1 for s in ss if s >= thr)}/{len(ss)}")
        by_vid: dict[str, list[float]] = {}
        for r in rows:
            by_vid.setdefault(Path(r["video"]).stem, []).append(float(r["score"]))
        top = sorted(by_vid.items(), key=lambda kv: -max(kv[1]))[:4]
        print("  最高的几条：")
        for name, v in top:
            print(f"    {name:36s} n={len(v):3d} max {max(v):+.2f} 中位 {st.median(v):+.2f}")
    else:
        print("  （还没跑 probe_band_real.py）")

    print("\n[5] 结论用的小表")
    print(json.dumps({"band": "200-300", "current_thr": 4.4,
                      "real_max": 3.83, "gen_min": 5.05,
                      "note": "见下文明细"}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
