# -*- coding: utf-8 -*-
"""钻演期的观察器：每 2 秒记一行桌宠状态 + 活跃会话，落 `out/drill_watch.log`。

为什么单独一个：`metrics_watch.py` 是一分钟一行，够看 CPU/复核，但看不到
「球红了几秒」「哪一句进了 alert」这类秒级的东西。钻演复盘全靠它。

只用两个廉价接口：`/api/pet/state`（进程内快照）和 `/api/stats/sessions`
（读账本 + 活跃表，不触发复核）。**不碰 /healthz**（它会走生成轴状态）。

用法：
    python tools/drill_watch.py            # 跑到 Ctrl-C
    python tools/drill_watch.py --minutes 40
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.1:8000"
OUT = ROOT / "out" / "drill_watch.log"


def token() -> str:
    p = ROOT / "secrets.bat"
    if p.exists():
        import re

        m = re.search(r'set\s+"?SHENYING_TOKEN=([^\s"]+)', p.read_text(encoding="gbk", errors="ignore"))
        if m:
            return m.group(1)
    return "dev-token"


def get(path: str, tok: str) -> dict:
    req = urllib.request.Request(BASE + path, headers={"Authorization": f"Bearer {tok}"})
    try:
        with urllib.request.urlopen(req, timeout=4) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception as e:  # noqa: BLE001
        return {"_err": type(e).__name__}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=0, help="跑多少分钟，0=一直跑")
    ap.add_argument("--every", type=float, default=2.0)
    a = ap.parse_args()
    tok = token()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    end = time.time() + a.minutes * 60 if a.minutes else 0
    print(f"[drill] 开始记录 → {OUT}（每 {a.every}s；{'一直跑' if not a.minutes else f'{a.minutes} 分钟'}）", flush=True)
    prev_pet = None
    with OUT.open("a", encoding="utf-8") as f:
        f.write(f"\n# ===== 采集开始 {time.strftime('%Y-%m-%d %H:%M:%S')} =====\n")
        while not end or time.time() < end:
            now = time.strftime("%H:%M:%S")
            pet = get("/api/pet/state", tok)
            ses = get("/api/stats/sessions?limit=3", tok)
            items = ses.get("items") or []
            live_row = None
            for it in items:
                if it.get("ended_at") in (None, "", 0):
                    live_row = it
                    break
            st = pet.get("status")
            lv = pet.get("message_level")
            ev = pet.get("evidence") or {}
            line = (f"[{now}] pet={st}/{lv} age={pet.get('age_s')} "
                    f"meeting={((pet.get('meeting') or {}).get('source'))} audio={pet.get('audio_source')} "
                    f"scam={ev.get('scam_level')}/{ev.get('scam_rule')} voice_p={ev.get('voice_p')} "
                    f"reason={ev.get('reason')}")
            if live_row:
                line += (f" | live sid={live_row.get('sid')} ff={live_row.get('face_frames')} "
                         f"reason={live_row.get('reason')} level={live_row.get('level')}")
            elif ses.get("_err"):
                line += f" | sessions_err={ses['_err']}"
            f.write(line + "\n")
            f.flush()
            if (st, lv) != prev_pet:
                print(line, flush=True)
                prev_pet = (st, lv)
            time.sleep(a.every)
    print(f"[drill] 结束，共 {sum(1 for _ in OUT.open(encoding='utf-8'))} 行", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
