# -*- coding: utf-8 -*-
"""跑一组首警延迟实测：3 条强假样本 + 1 条真人反向对照，结果汇总成一张表。

用法（在 素材与源码 下）：
    python tools\\run_latency_suite.py
输出：
    鉴真基线测试\\结果\\验收\\latency-<clip>.csv   逐条回包
    鉴真基线测试\\结果\\验收\\latency-suite.csv   汇总表
"""
from __future__ import annotations

import csv
import json
import subprocess
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent
PROJ = SRC.parent
BASE = PROJ.parent / "鉴真基线测试"
OUT = BASE / "结果" / "验收"
PY = sys.executable

CASES = [
    ("fake", "FF-dlc-gptsov-p04-s1-052a03", BASE / "视频/v2/FF/FF-dlc-gptsov-p04-s1-052a03.mp4"),
    ("fake", "FF-dlc-gptsov-p07-s1-610630", BASE / "视频/v2/FF/FF-dlc-gptsov-p07-s1-610630.mp4"),
    ("fake", "FR-dlc-na-p03-x-6cedd3", BASE / "视频/v2/FR/FR-dlc-na-p03-x-6cedd3.mp4"),
    ("real", "L0-real--04_office-p04", BASE / "视频/v2/L0/L0-real--04_office-p04.mp4"),
    ("real", "L0-real--06_office-p06", BASE / "视频/v2/L0/L0-real--06_office-p06.mp4"),
]

SUMMARY = OUT / "latency-suite.csv"
rows = []

for kind, name, path in CASES:
    if not path.exists():
        print(f"[SKIP] 缺 {path}")
        continue
    out_csv = OUT / f"latency-{name}.csv"
    cmd = [PY, str(SRC / "probe_alarm_latency.py"),
           "--video", str(path), "--seconds", "30", "--tail", "14",
           "--out", str(out_csv)]
    print(f"\n===== {kind}  {name} =====", flush=True)
    p = subprocess.run(cmd, cwd=str(PROJ), capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    tail = "\n".join((p.stdout or "").strip().splitlines()[-9:])
    print(tail, flush=True)

    # 从 probe 的 stdout 里抓三个数
    first_high = first_alarm = None
    p50 = None
    for line in (p.stdout or "").splitlines():
        if "首次 level=high" in line and "—" not in line:
            try:
                first_high = float(line.split(":")[-1].strip().rstrip(" s"))
            except ValueError:
                pass
        if "首次 gated" in line:
            seg = line.split(":")[-1].strip()
            if "未告警" not in seg:
                try:
                    first_alarm = float(seg.rstrip(" s"))
                except ValueError:
                    pass
        if "p_fake" in line and "p50=" in line:
            for part in line.split():
                if part.startswith("p50="):
                    p50 = float(part[4:])
    rows.append(dict(clip=name, kind=kind, p50=p50,
                     first_high_s=first_high, first_alarm_s=first_alarm,
                     rc=p.returncode))
    with SUMMARY.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

print(f"\n汇总已写 {SUMMARY}")
