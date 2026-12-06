"""T11 单臂测量：起客户端跑 N 秒，打印一行统计（供 A/B 对比）。

用法：python tools/_t11_arm.py --label A --seconds 175 --title T11A
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def token() -> str:
    sec = (ROOT / "secrets.bat").read_text(encoding="gbk", errors="ignore")
    m = re.search(r'set\s+"?SHENYING_TOKEN=([^\s"]+)', sec)
    return m.group(1) if m else ""


def sessions() -> list[dict]:
    req = urllib.request.Request(
        "http://127.0.0.1:8000/api/sessions", headers={"X-API-Key": token()}
    )
    data = json.load(urllib.request.urlopen(req, timeout=5))
    return data.get("live") or data.get("recent") or []


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", default="A")
    ap.add_argument("--seconds", type=int, default=175)
    ap.add_argument("--title", default="")
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    title = a.title or f"T11{a.label}"

    subprocess.run(["taskkill", "/F", "/IM", "ShenYingGuard.exe"], capture_output=True)
    time.sleep(2)
    exe = ROOT / "dist" / "ShenYingGuard" / "ShenYingGuard.exe"
    proc = subprocess.Popen([str(exe), "--title", title, "--i-consent", "--autostart"],
                            cwd=str(ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    print(f"[client] pid={proc.pid} title={title}", flush=True)
    t0 = time.time()
    while time.time() - t0 < a.seconds:
        time.sleep(15)
        try:
            rows = sessions()
            if rows:
                k = rows[0]
                print(f"  t={k.get('duration_s'):.0f}s frames={k.get('face_frames')} "
                      f"no_result={k.get('faces_no_result')}", flush=True)
        except Exception as exc:  # noqa: BLE001
            print(f"  [poll] {exc}", flush=True)

    rows = sessions()
    proc.terminate()
    if not rows:
        print("[FAIL] 没有会话")
        return 3
    k = rows[0]
    r = k.get("recheck") or {}
    line = (f"{a.label},{k.get('duration_s'):.1f},{k.get('face_frames')},"
            f"{k.get('faces_no_result')},{k.get('small_face_frames')},"
            f"{k.get('reference_frames')},{k.get('faces_too_small')},"
            f"{r.get('runs')},{r.get('ok')},{r.get('invalid')},{r.get('slow')},{r.get('dropped')},"
            f"{r.get('latency_p50_ms')}")
    print("LABEL,seconds,frames,no_result,small,reference,too_small,runs,ok,invalid,slow,dropped,p50")
    print(line, flush=True)
    if a.out:
        Path(a.out).write_text(line + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
