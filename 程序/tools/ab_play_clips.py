"""逐条播放换脸片子，量"客户端链路里的 p 中位"（演示选片用）。

为什么需要它：同一条片子，系统播放器（脸 113px）在客户端拿到 0.29~0.78，
我们自己 1:1 播放（脸 ~200px）能到 0.78，裁脸重编码反而掉到 0.66 —— 说明
分数对"链路细节"极敏感。演示前必须按**真实链路**逐条量一遍，挑稳的用。

用法：
    python tools/ab_play_clips.py --clips A_p01_to_p03 A_p02_to_p01 --seconds 32
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable
CLIP_DIR = ROOT.parent / "鉴真基线测试" / "视频" / "AI视频" / "AI视频" / "A_换脸"
LOG = ROOT / "out" / "svc_ours.log"
EXE = ROOT / "dist" / "ShenYingGuard" / "ShenYingGuard.exe"


def token() -> str:
    txt = (ROOT / "secrets.bat").read_text(encoding="gbk", errors="ignore")
    return re.search(r'set\s+"?SHENYING_TOKEN=([^\s"]+)', txt).group(1)


def session() -> dict | None:
    req = urllib.request.Request("http://127.0.0.1:8000/api/sessions",
                                 headers={"X-API-Key": token()})
    data = json.load(urllib.request.urlopen(req, timeout=5))
    rows = data.get("live") or data.get("recent") or []
    return rows[0] if rows else None


def recent_p(n: int = 8) -> list[float]:
    txt = LOG.read_text(encoding="utf-8", errors="ignore")
    return [float(m) for m in re.findall(
        r"\[recheck\] 轮次 \d+ 完成 [\d.]+s（上游 \d+ms, p=([\d.]+)", txt)][-n:]


def kill(name: str) -> None:
    subprocess.run(["taskkill", "/F", "/IM", name], capture_output=True)


def kill_players() -> None:
    ps = subprocess.run(
        ["powershell", "-NoProfile", "-Command",
         "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
         "Where-Object { $_.CommandLine -like '*play_video_window*' } | "
         "ForEach-Object { $_.ProcessId }"],
        capture_output=True, text=True).stdout.split()
    for pid in ps:
        subprocess.run(["taskkill", "/F", "/PID", pid], capture_output=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--clips", nargs="+", required=True)
    ap.add_argument("--seconds", type=int, default=32)
    ap.add_argument("--settle", type=int, default=6)
    args = ap.parse_args()

    results = []
    for name in args.clips:
        clip = CLIP_DIR / f"{name}.mp4"
        if not clip.exists():
            print(f"[跳过] 找不到 {clip}")
            continue
        kill_players()
        kill("ShenYingGuard.exe")
        time.sleep(1)

        player = subprocess.Popen(
            [PY, str(ROOT / "tools" / "play_video_window.py"), "--video", str(clip),
             "--autosize", "--crop-h", "1320", "--title", "SY-CLIP"],
            cwd=str(ROOT))
        time.sleep(4)
        subprocess.Popen([str(EXE), "--title", "SY-CLIP", "--i-consent", "--autostart"])
        time.sleep(args.settle)
        base = len(recent_p(9999))

        time.sleep(args.seconds)
        ps = recent_p(9999)[base:]
        s = session() or {}
        med = statistics.median(ps) if ps else float("nan")
        results.append((name, s.get("face_frames"), s.get("grades"), med, ps))
        print(f"{name}: 发帧 {s.get('face_frames')} | 档位 {s.get('grades')} | "
              f"p 中位 {med:.3f}（{len(ps)} 轮，{min(ps) if ps else -1:.2f}~{max(ps) if ps else -1:.2f}）",
              flush=True)

        player.terminate()
        kill("ShenYingGuard.exe")
        time.sleep(1)

    print("\n=== 汇总（按 p 中位降序）===")
    for name, frames, grades, med, ps in sorted(results, key=lambda r: -(r[3] or 0)):
        fused = med * 0.9
        verdict = "高危" if fused >= 0.70 else ("未定" if fused >= 0.45 else "正常")
        print(f"  {name:16s} p={med:.3f} → 融合 {fused:.3f} → {verdict}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
