# -*- coding: utf-8 -*-
"""2102 归因：把「上游说没检测到人脸」的样本聚成一份可复核的 JSON。

## 它解决什么问题

12-02 那天 `faces_no_result 289`，界面上是一片"等待复核"，但**一张图都没留**，
只能猜。`server/core/recheck_dump.py` 现在会在失败时把补丁落盘并逐帧归因（A 没脸 /
B 脸横着 / C 框错位），这份脚本负责把那些落盘聚成一份 2号 能直接看的批次文件：

    鉴真基线测试/结果/验证/2102_batch10.json

## 两个取向（跟其余工具不同，先说清）

1. **样本不够也出文件**。要 10 条，只有 3 条时仍然写 `status="insufficient"` 的 JSON
   并返回 0 —— 因为它回答的是"现在能归因多少"，不是"够不够 10 条"。返回非 0 会让
   调用方以为工具坏了（`demo_check` 也踩过这个坑）。
2. **不猜没落盘的东西**。日志里只有"2102 出现了几次"，没有图就无法归因；本脚本只读
   dump 目录，绝不从日志反推类别。

## 怎么攒样本

    set SHENYING_DUMP_2102=1            打开落盘（默认关）
    set SHENYING_DUMP_2102_DIR=<目录>   不改就用 <项目>/_对话与产物/recheck_dump
    起服务端 → 开一场会 → 让画面出现"脸很小 / 侧过去 / 走开"几种情况

然后用本脚本聚合。配额默认 120 个样本（`SHENYING_DUMP_2102_MAX`）。

## 一条实测事实（写进 JSON 的 notes）

我们自己的 YuNet 对 90° 旋转的脸，在「不旋转」那一档就能检出 —— 所以真实样本里
**B 类会很少**，落盘大多数是 C。真正对朝向敏感的是上游那个检测器，不是我们。
这条不写下来，后来的人会以为"B 类少 = 实现有 bug"。
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]          # 素材与源码/
PROJECT = ROOT.parent
DEFAULT_DUMP = PROJECT / "_对话与产物" / "recheck_dump"
DEFAULT_OUT = PROJECT / "鉴真基线测试" / "结果" / "验证" / "2102_batch10.json"

LEGEND = {
    "A": "没脸（补丁里真没有人）",
    "B": "脸横着（只有转 90/270 才检出）",
    "C": "框错位/被挡（正立能检出）",
    "?": "读不出来",
}


def _read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def load_sample(d: Path) -> dict | None:
    """读一个样本目录。verdict.json 是归因结果，outcome.json 是上游原话。"""
    if not d.is_dir():
        return None
    verdict = _read_json(d / "verdict.json")
    if not verdict:
        return None
    outcome = _read_json(d / "outcome.json") or {}
    per = verdict.get("per_frame") or []
    faces = sum(1 for f in per if f.get("face"))
    rotations: dict[str, int] = {}
    for f in per:
        for deg, box in (f.get("rotations") or {}).items():
            if box:
                rotations[str(deg)] = rotations.get(str(deg), 0) + 1
    latency = outcome.get("latency_ms") or outcome.get("elapsed_ms")
    return {
        "id": d.name,
        "category": str(verdict.get("category") or "?"),
        "frames": len(per),
        "faces": faces,
        "upstream": str(outcome.get("reason") or outcome.get("note") or "")[:120],
        "latency_ms": int(latency) if isinstance(latency, (int, float)) else None,
        "rotations": rotations,
        "picked_rotation": verdict.get("picked_rotation"),
    }


def aggregate(root: Path, need: int) -> dict:
    samples: list[dict] = []
    for d in sorted(root.glob("*")) if root.is_dir() else []:
        one = load_sample(d)
        if one:
            samples.append(one)

    by_cat = {k: 0 for k in LEGEND}
    for s in samples:
        by_cat[s["category"] if s["category"] in by_cat else "?"] += 1
    frames = sum(s["frames"] for s in samples)
    by_rot: dict[str, int] = {}
    for s in samples:
        for deg, n in s["rotations"].items():
            by_rot[deg] = by_rot.get(deg, 0) + n
    lat = [s["latency_ms"] for s in samples if isinstance(s["latency_ms"], int)]
    reasons: dict[str, int] = {}
    for s in samples:
        key = s["upstream"] or "(无)"
        reasons[key] = reasons.get(key, 0) + 1

    total = len(samples)
    out = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source_root": str(root),
        "status": "ok" if total >= need else "insufficient",
        "need": need,
        "sampled": total,
        "frames": frames,
        "by_category": by_cat,
        "by_category_pct": {k: (round(v / total, 4) if total else 0.0) for k, v in by_cat.items()},
        "by_rotation": dict(sorted(by_rot.items())),
        "all_frames_no_face": sum(1 for s in samples if s["frames"] and s["faces"] == 0),
        "upstream_reasons": dict(sorted(reasons.items(), key=lambda kv: -kv[1])[:6]),
        "latency_ms": (
            {"min": min(lat), "median": int(statistics.median(lat)), "max": max(lat)}
            if lat else None
        ),
        "samples": samples,
        "notes": [
            "B 类（脸横着）在真实样本里会很少：我们自己的 YuNet 对 90° 旋转的脸"
            "在「不旋转」档就能检出，所以大概率落 C；对朝向敏感的是上游检测器。",
            "类别来自本机 YuNet 四朝向试检，与上游判据不完全等价，只能作归因参考。",
        ],
    }
    if total < need:
        out["missing"] = need - total
        out["how_to_collect"] = [
            "设 SHENYING_DUMP_2102=1 再起服务端（默认关，生产要安静）",
            "开一场会议，让画面出现：人脸很小 / 侧过去 / 人走开 三种情况各若干分钟",
            "跑完再执行本脚本；配额默认 120 个样本（SHENYING_DUMP_2102_MAX）",
        ]
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="2102 失败样本归因汇总（样本不足也出文件）")
    ap.add_argument("--dir", default=os.getenv("SHENYING_DUMP_2102_DIR") or str(DEFAULT_DUMP),
                    help="落盘根目录（默认取 SHENYING_DUMP_2102_DIR 或 _对话与产物/recheck_dump）")
    ap.add_argument("--out", default=str(DEFAULT_OUT), help="批次 JSON 输出路径")
    ap.add_argument("--need", type=int, default=10, help="认为足够的最小样本数（默认 10）")
    args = ap.parse_args(argv)

    root = Path(args.dir)
    out = Path(args.out)
    data = aggregate(root, max(1, args.need))

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")

    if data["status"] == "insufficient":
        print(f"[SKIP] 样本不足：{data['sampled']}/{data['need']}（{root}）")
        for line in data["how_to_collect"]:
            print("       " + line)
        print(f"[已写] {out}（status=insufficient，等样本攒够再跑一次）")
        return 0

    print(f"样本 {data['sampled']} 个 / {data['frames']} 帧（{root}）")
    print(f"{'类别':<4}{'含义':<26}{'样本':>6}{'占比':>8}")
    for k, name in LEGEND.items():
        n = data["by_category"].get(k, 0)
        if n or k != "?":
            print(f"{k:<4}{name:<26}{n:>6}{data['by_category_pct'].get(k, 0):>7.0%}")
    if data["by_rotation"]:
        print("检出人脸的帧里朝向分布：" + "  ".join(f"{k}°={v}" for k, v in data["by_rotation"].items()))
    print(f"整批都没脸的样本：{data['all_frames_no_face']}/{data['sampled']}")
    if data["latency_ms"]:
        m = data["latency_ms"]
        print(f"上游延迟 ms：min {m['min']} / 中位 {m['median']} / max {m['max']}")
    print(f"[已写] {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
