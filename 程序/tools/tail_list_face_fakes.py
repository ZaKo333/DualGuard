"""按 v1 抽样口径，给"换脸类"全部假样本重算一遍，出真尾巴清单。

为什么单独写一个：`sample_spec.py --dir` 会把 341 条"只换声"样本也扫进来，
那些脸是真脸、分数天然低，混进尾巴清单会把"该收敛的"误报成"模型不行"。
这里只收换脸类（排除 `E_只换声` / `RF`），并且按工具分组出表。

用法（先确保 20091 在听）：
    python tools/tail_list_face_fakes.py                    # 全量 234 条
    python tools/tail_list_face_fakes.py --limit 40         # 先抽 40 条试跑
    python tools/tail_list_face_fakes.py --no-stability     # 跳过第二次抽样（快一倍）
"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from client.facedet import FaceDet  # noqa: E402
from tools.sample_spec import STABLE_DELTA, read_key, run_one  # noqa: E402

BASE = Path(__file__).resolve().parents[2]
FAKE_DIR = BASE / "鉴真基线测试" / "视频" / "AI视频"
OUT = BASE / "鉴真基线测试" / "结果" / "换脸类-尾巴清单.csv"
# 注意：这里要传"基址"，`sample_spec.post_batch` 会自己接上 /api/v1/detect/cascade。
# 传完整 endpoint 会拼成 .../cascade/api/v1/detect/cascade → 404（2026-12-02 踩过）。
URL = "http://127.0.0.1:20091"

# 脸是"换过的"才算换脸类；这两个工具只换声，脸是真的，不该进人脸统计
VOICE_ONLY = {"E_只换声", "RF"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out", default=str(OUT))
    ap.add_argument("--no-stability", action="store_true")
    ap.add_argument("--recheck-tail", default="", metavar="CSV",
                    help="只对已有 CSV 里 p75 低于 --tail-below 的条目补稳定性复核")
    ap.add_argument("--tail-below", type=float, default=0.75)
    args = ap.parse_args()

    key = read_key()
    if args.recheck_tail:
        # 只补"尾巴"那几条的第二次抽样：全量跑两次太贵，而稳定性只在尾巴上影响结论。
        prev = list(csv.DictReader(Path(args.recheck_tail).open(encoding="utf-8-sig")))
        names = {r["file"] for r in prev if float(r["p75"] or 0) < args.tail_below}
        clips = [p for p in sorted(FAKE_DIR.rglob("*.mp4"))
                 if p.parent.name not in VOICE_ONLY and p.name in names]
        print(f"尾巴复核：{len(clips)} 条（p75 < {args.tail_below}）")
    else:
        clips = [p for p in sorted(FAKE_DIR.rglob("*.mp4")) if p.parent.name not in VOICE_ONLY]
        if args.limit:
            clips = clips[:: max(1, len(clips) // args.limit)][: args.limit]
        print(f"换脸类样本 {len(clips)} 条（已排除 {'/'.join(sorted(VOICE_ONLY))}）")

    det = FaceDet()
    rows = []
    for i, path in enumerate(clips, 1):
        try:
            # 两遍抽样：第一遍 t0、第二遍 t0+0.5s，两次段级 p75 的差就是稳定性。
            a = run_one(path, det, URL, key, t0_extra=0.0)
            if args.no_stability:
                a["p75_b"] = a["p75"]
            else:
                b = run_one(path, det, URL, key, t0_extra=0.5)
                a["p75_b"] = b["p75"]
            delta = abs((a["p75"] or 0) - (a["p75_b"] or 0))
            a["delta"] = round(delta, 4)
            a["stable"] = delta <= STABLE_DELTA
        except Exception as e:  # noqa: BLE001
            print(f"[{i}/{len(clips)}] {path.name} 失败：{type(e).__name__}: {e}")
            continue
        r = a
        row = {
            "tool": path.parent.name,
            "file": path.name,
            # run_one 的键是 face_px_median / n_frames_used，不是 face_px / frames
            # （2026-12-02 第一次跑打印了满屏 face=None Δ=None，就是这里读错了）
            "face_px": r["face_px_median"],
            "p75": r["p75"],
            "p75_b": r["p75_b"],
            "delta": r["delta"],
            "stable": r["stable"],
            "frames": r["n_frames_used"],
            "duration": r["duration"],
            "grade_hist": r["grade_hist"],
        }
        rows.append(row)
        flag = "" if row["stable"] in (True, "true", "True") else "  <未稳定>"
        print(f"[{i}/{len(clips)}] {row['tool']:12} {path.name[:38]:38} "
              f"face={row['face_px']} p75={row['p75']} Δ={row['delta']}{flag}")

    if not rows:
        print("一条都没算出来")
        return 1

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    vals = sorted(float(r["p75"]) for r in rows if r["p75"] == r["p75"])
    n = len(vals)
    print(f"\n=== 换脸类 n={n} ===")
    print(f"p50 {vals[n//2]:.3f} | p10 {vals[n//10]:.3f} | p05 {vals[n//20]:.3f} | min {vals[0]:.3f}")
    for thr in (0.50, 0.60, 0.70):
        low = [r for r in rows if float(r["p75"]) < thr]
        print(f"  低于 {thr:.2f}: {len(low)}/{n}")

    print("\n按工具（p75 中位 / 低于 0.60 的条数）:")
    by_tool: dict[str, list[float]] = {}
    for r in rows:
        by_tool.setdefault(r["tool"], []).append(float(r["p75"]))
    for tool in sorted(by_tool):
        v = sorted(by_tool[tool])
        low = sum(1 for x in v if x < 0.60)
        print(f"  {tool:12} n={len(v):3} 中位 {v[len(v)//2]:.3f} 最低 {v[0]:.3f} <0.60: {low}")

    print(f"\nCSV: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
