"""T11 A/B：跑一段会话，回来统计 faces_no_result / recheck invalid。

用法（服务已按需要的环境变量重启好）：
    python tools/_t11_run.py --label A --seconds 180

它只做四件事：找会议窗 → 起客户端 → 轮询 /api/sessions → 收尾打一行 CSV。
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
sys.path.insert(0, str(ROOT))

from tools.probe_windows import enum_windows  # noqa: E402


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


def find_meeting() -> int:
    best, best_area = 0, 0
    for w in enum_windows():
        if "wemeetapp" not in (w.exe or "").lower():
            continue
        if "会议" not in (w.title or "") or not w.visible or w.minimized:
            continue
        area = int(w.width) * int(w.height)
        print(f"[win] hwnd={w.hwnd} {w.width}x{w.height} area={area} {w.title}")
        if area > best_area:
            best, best_area = w.hwnd, area
    return best


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", default="A")
    ap.add_argument("--seconds", type=int, default=180)
    ap.add_argument("--title", default="")
    args = ap.parse_args()

    hwnd = find_meeting()
    if not hwnd:
        print("[FAIL] 没找到会议窗口")
        return 2
    title = args.title or f"T11-{args.label}"

    subprocess.run(["taskkill", "/F", "/IM", "ShenYingGuard.exe"], capture_output=True)
    proc = subprocess.Popen(
        [str(ROOT / "dist" / "ShenYingGuard" / "ShenYingGuard.exe"),
         "--title", title, "--i-consent", "--autostart"],
        cwd=str(ROOT),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    print(f"[client] pid={proc.pid} title={title}")

    time.sleep(40)                       # 等首帧 + 第一轮复核
    snaps: list[dict] = []
    while True:
        try:
            rows = sessions()
            if rows:
                k = rows[0]
                r = k.get("recheck") or {}
                snaps.append({
                    "t": round(k.get("duration_s", 0), 1),
                    "frames": k.get("face_frames"),
                    "no_result": k.get("faces_no_result"),
                    "reference": k.get("reference_frames"),
                    "small": k.get("small_face_frames"),
                    "runs": r.get("runs"), "ok": r.get("ok"), "invalid": r.get("invalid"),
                })
        except Exception as exc:  # noqa: BLE001
            print(f"[poll] {exc}")
        last = snaps[-1] if snaps else {}
        print(f"[poll] t={last.get('t')}s frames={last.get('frames')} "
              f"no_result={last.get('no_result')} runs={last.get('runs')}/{last.get('ok')}/{last.get('invalid')}")
        if last.get("t", 0) >= args.seconds:
            break
        time.sleep(10)

    proc.terminate()
    if not snaps:
        print("[FAIL] 没拿到会话")
        return 3
    first, last = snaps[0], snaps[-1]
    print("\n=== 结果 ===")
    print(f"label={args.label} 时长={last['t']}s 发帧={last['frames']} "
          f"无结果={last['no_result']} 参考档={last['reference']} 小脸={last['small']} "
          f"复核 runs={last['runs']} ok={last['ok']} invalid={last['invalid']}")
    rate = (last["no_result"] / last["frames"] * 100) if last["frames"] else 0
    inv = (last["invalid"] / last["runs"] * 100) if last["runs"] else 0
    print(f"无结果率={rate:.1f}%  复核无效率={inv:.1f}%")
    return 0


if __name__ == "__main__":
    sys.exit(main())
