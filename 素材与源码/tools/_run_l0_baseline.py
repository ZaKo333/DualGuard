# -*- coding: utf-8 -*-
"""跑 7 条 L0 真人样本的基线（p_fake_patch 为主口径），结果落 结果\\ 下。

用生产同一条链路：抽帧 → 裁"人脸+22% 边距" → 缩放 → 打上游 cascade。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent          # 素材与源码
BASE = ROOT.parent / "鉴真基线测试"
VIDEOS = sorted((BASE / "视频" / "L0").glob("L0-real--*_office-p0*.mp4"))
RESULTS = BASE / "结果"
RESULTS.mkdir(parents=True, exist_ok=True)

def read_bat(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in path.read_text(encoding="gbk", errors="ignore").splitlines():
        m = re.match(r'set\s+"?([A-Za-z_]+)=([^"]*)"?', line.strip(), re.I)
        if m:
            out[m.group(1).upper()] = m.group(2)
    return out

sc = read_bat(ROOT / "secrets.bat")
key = sc.get("SHENYING_RECHECK_KEY", "")
port = os.environ.get("SHENYING_PORT_FACE", "20091")

print(f"样本 {len(VIDEOS)} 条 → {RESULTS}")
cmd = [sys.executable, str(ROOT / "tools" / "baseline_run.py"),
       "--allow-suffix",
       "--gen-url", f"http://127.0.0.1:{port}",
       "--key", key,
       "--out", str(RESULTS / "baseline_l0.csv"),
       "--json-out", str(RESULTS / "baseline_l0.json"),
       "--metrics-out", str(RESULTS / "baseline_l0_metrics.json"),
       "--frames", "16", "--fps", "4", "--no-audio"]
cmd += [str(v) for v in VIDEOS]
# 打印时把 key 打码：这行会进日志，别把密钥留在 text 文件里。
safe = " ".join("***" if (i and cmd[i - 1] == "--key") else c for i, c in enumerate(cmd[:8]))
print(safe, f"... 共 {len(VIDEOS)} 个视频")
rc = subprocess.call(cmd)
print("exit", rc)

if (RESULTS / "baseline_l0_metrics.json").exists():
    m = json.loads((RESULTS / "baseline_l0_metrics.json").read_text(encoding="utf-8"))
    print(json.dumps(m, ensure_ascii=False, indent=2)[:1500])
