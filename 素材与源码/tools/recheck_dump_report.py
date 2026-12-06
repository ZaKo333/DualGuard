# -*- coding: utf-8 -*-
"""把 `_对话与产物/recheck_dump` 里落下的 2102 样本按 A/B/C 归因汇总。

回答一个问题：**那 23% 的"无结论"里，多少是没脸、多少是脸横着、多少是框错位。**

    python tools/recheck_dump_report.py
    python tools/recheck_dump_report.py --dir <自定义目录> --csv out/2102.csv

不看图也能读：每条样本写入时已经由 `server/core/recheck_dump.py` 用 YuNet
四朝向检过一遍，结论在 `verdict.json`。这里只做汇总与交叉表。
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
ROOT = HERE.parent
DEFAULT_DIR = ROOT / "_对话与产物" / "recheck_dump"

LEGEND = {"A": "没脸", "B": "脸横着", "C": "框错位/其他"}


def load_one(d: Path) -> dict | None:
    v = d / "verdict.json"
    if not v.exists():
        return None
    try:
        data = json.loads(v.read_text(encoding="utf-8"))
    except Exception:
        return None
    o = {}
    op = d / "outcome.json"
    if op.exists():
        try:
            o = json.loads(op.read_text(encoding="utf-8"))
        except Exception:
            o = {}
    m = {}
    mp = d / "meta.json"
    if mp.exists():
        try:
            m = json.loads(mp.read_text(encoding="utf-8"))
        except Exception:
            m = {}
    return {"dir": d.name, "category": data.get("category", "?"),
            "per_frame": data.get("per_frame") or [],
            "note": o.get("note", ""), "latency_ms": o.get("latency_ms"),
            "frames": o.get("frames") or len(data.get("per_frame") or []),
            "grade": m.get("grade")}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=str(DEFAULT_DIR))
    ap.add_argument("--csv", default=str(HERE / "out" / "recheck_dump_report.csv"))
    args = ap.parse_args()

    root = Path(args.dir)
    if not root.exists():
        print(f"[空] 还没有落盘样本：{root}\n"
              f"     排查时先设 SHENYING_DUMP_2102=1 再起服务端。")
        return 0

    rows = [r for r in (load_one(d) for d in sorted(root.iterdir()) if d.is_dir()) if r]
    if not rows:
        print(f"[空] 目录里没有可读样本：{root}")
        return 0

    cat = Counter(r["category"] for r in rows)
    total = len(rows)
    print(f"样本 {total} 个（{root}）")
    print(f"{'类别':<4}{'含义':<14}{'个数':>5}{'占比':>8}")
    for k in ("A", "B", "C"):
        n = cat.get(k, 0)
        print(f"{k:<4}{LEGEND[k]:<14}{n:>5}{n/max(1, total):>7.0%}")
    if cat.get("?"):
        print(f"{'?':<4}{'读不出来':<14}{cat['?']:>5}")

    # 逐帧分布：一个样本 6 帧可能一半 A 一半 C，按帧统计更接近真相
    frame_cat = Counter()
    rot = Counter()
    for r in rows:
        for f in r["per_frame"]:
            frame_cat[f.get("category", "?")] += 1
            if f.get("face"):
                rot[str(f.get("picked_rotation"))] += 1
    nf = sum(frame_cat.values())
    print(f"\n按帧（{nf} 帧）：" + "  ".join(
        f"{k}={frame_cat.get(k,0)}（{frame_cat.get(k,0)/max(1,nf):.0%}）" for k in ("A", "B", "C")))
    if rot:
        print("检出人脸的帧里，朝向分布：" + "  ".join(f"{k}°={v}" for k, v in sorted(rot.items())))

    # 严重程度：整个样本都失败 vs 只有个别帧失败——后者说明只是"批次里混了坏帧"
    allbad = sum(1 for r in rows if all(f.get("category") == "A" for f in r["per_frame"]))
    print(f"\n整批 6 帧都没脸的样本：{allbad}/{total}"
          "（这些是「框完全错位/画面切走」，与模型无关）")

    out = Path(args.csv)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["dir", "category", "frames", "face_frames", "rotations",
                    "grade", "latency_ms", "note"])
        for r in rows:
            pf = r["per_frame"]
            w.writerow([r["dir"], r["category"], r["frames"],
                        sum(1 for x in pf if x.get("face")),
                        "/".join(str(x.get("picked_rotation")) for x in pf if x.get("face")),
                        r.get("grade"), r.get("latency_ms"), (r.get("note") or "")[:120]])
    print(f"\n明细 → {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
