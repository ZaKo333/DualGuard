# -*- coding: utf-8 -*-
"""一次「掐表彩排」：幕4（换脸视频 → 首警）+ 幕5A（合成声 → 声音报警）。

目的：54 号剧本里写的 5.5~7.5 秒 / 9.6 秒都是历史实测值，这次用同一套脚本
把两幕连起来跑一遍，输出"从按下开始到现在"的真实墙钟，作为今晚演练的计时底稿。

用法：python tools\\rehearsal_timing.py --hwnd 25825738
前提：媒体播放器里那段换脸视频正在播；桌宠跑在回环上（--source loopback）。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import threading
import time
import urllib.request
import wave
from pathlib import Path

API = "http://127.0.0.1:8000"
CAP = "http://127.0.0.1:8770"
ROOT = Path(__file__).resolve().parents[2]   # tools\ 上一层是 素材与源码，再上一层是项目根


def token() -> str:
    txt = (ROOT / "素材与源码" / "secrets.bat").read_text(encoding="utf-8", errors="replace")
    m = re.search(r"SHENYING_TOKEN\s*=\s*([^\s\r\n\"]+)", txt)
    return m.group(1) if m else "dev-token"


TOK = token()
AUTH = {"Authorization": f"Bearer {TOK}", "X-API-Key": TOK}


def get_json(url: str, timeout: float = 5.0) -> dict:
    # 8000 的只读接口要 Bearer 头；用 ?token= 查询串会 401 UNAUTHORIZED
    req = urllib.request.Request(url, headers=AUTH)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def post_json(url: str, payload: dict, timeout: float = 10.0) -> dict:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={**AUTH, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def sessions() -> dict:
    return get_json(f"{API}/api/sessions")


def pet_state() -> dict:
    return get_json(f"{API}/api/pet/state")


def live_row() -> dict | None:
    try:
        live = sessions().get("live") or []
    except Exception:  # noqa: BLE001
        return None
    return live[0] if live else None


def act4(hwnd: int, budget_s: float = 25.0) -> dict:
    """幕4：开始采集 → 等首警。返回墙钟与首警 ms。"""
    print("[幕4] 开始采集 ...", flush=True)
    t0 = time.monotonic()
    r = post_json(f"{CAP}/capture/start", {"hwnd": int(hwnd)})
    print(f"[幕4] start ok={r.get('ok')} sid={r.get('sid', '-')}", flush=True)

    first_alarm = None
    wall = None
    last = None
    while time.monotonic() - t0 < budget_s:
        time.sleep(0.5)
        row = live_row()
        if not row:
            continue
        last = row
        ms = row.get("first_alarm_ms")
        if ms:
            first_alarm = ms
            wall = round(time.monotonic() - t0, 2)
            break

    post_json(f"{CAP}/capture/stop", {})
    out = {
        "first_alarm_ms": first_alarm,
        "wall_to_alarm_s": wall,
        "face_frames": (last or {}).get("face_frames"),
        "face_fps": (last or {}).get("face_fps"),
        "reason": (last or {}).get("reason"),
        "grades": (last or {}).get("grades"),
        "sid": (last or {}).get("sid"),
    }
    print(f"[幕4] 首警 {first_alarm} ms（墙钟 {wall}s） reason={out['reason']}", flush=True)
    return out


def act5a(wav: Path, budget_s: float = 22.0) -> dict:
    """幕5A：外放合成声 → 等桌宠 alert。"""
    print(f"[幕5A] 播放 {wav.name} ...", flush=True)
    dur = 0.0
    with wave.open(str(wav)) as w:
        dur = round(w.getnframes() / w.getframerate(), 1)

    import winsound

    # 先等桌宠从上一轮的 alert 落回 listening，否则起始就是 alert 会直接误判成"已经报警"
    base = None
    t_wait = time.monotonic()
    while time.monotonic() - t_wait < 15.0:
        try:
            base = pet_state()
        except Exception:  # noqa: BLE001
            base = None
        if base and base.get("status") != "alert":
            break
        time.sleep(0.5)
    print(f"[幕5A] 起始状态 status={(base or {}).get('status')}", flush=True)

    started = time.monotonic()
    th = threading.Thread(target=lambda: winsound.PlaySound(str(wav), winsound.SND_FILENAME), daemon=True)
    th.start()

    t_alert = None
    while time.monotonic() - started < budget_s:
        time.sleep(0.3)
        try:
            st = pet_state()
        except Exception:  # noqa: BLE001
            continue
        if st.get("status") == "alert":
            t_alert = round(time.monotonic() - started, 2)
            break
    th.join(timeout=1.0)
    out = {"wav_s": dur, "alert_after_s": t_alert}
    print(f"[幕5A] 开口→报警 {t_alert}s（音频 {dur}s）", flush=True)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hwnd", type=int, required=True)
    ap.add_argument("--skip-act5", action="store_true")
    args = ap.parse_args()

    print(f"[env] pet token len={len(TOK)}", flush=True)
    try:
        st = pet_state()
        print(f"[env] 桌宠 status={st.get('status')} stale={st.get('stale')} "
              f"meeting={(st.get('meeting') or {}).get('active')}", flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"[env] 桌宠状态读不到：{exc}", flush=True)

    result = {"act4": act4(args.hwnd)}
    if not args.skip_act5:
        wav = ROOT / "_qa" / "demo" / "合成声-领导转账.wav"
        if wav.is_file():
            result["act5a"] = act5a(wav)
        else:
            print(f"[幕5A] 缺 {wav}", flush=True)

    print("\n=== 结果 ===")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
