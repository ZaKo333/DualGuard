# -*- coding: utf-8 -*-
"""演示链路端到端跑：主对 g233（生成）+ r131（真人），顺带验"全程静音"的兜底表现。

每个素材：
    起 show_image 靶子（--windowed 720 --motion）
    → 起打包客户端（--autostart）
    → 等 N 秒收数（/api/sessions + svc_ours.log 的 [generated] + 客户端窗口截图）
    → 收工

三件事一起验：
  1. 生成素材要出「疑似整脸生成」；真人素材要出「排除」且融合不报警；
  2. 全程**没有音频**（靶子是图片，会议也没声）→ 音频卡应显示「无声音」，融合走单模态，
     这就是 2号 要的"10 秒静音兜底"在演示里的样子；
  3. 分数要与离线对得上（±3 分内）。

跑：python tools/demo_pair_run.py
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]        # 素材与源码/
ROOT = HERE.parent
PY = sys.executable
OUT = HERE / "out"
GEN_DIR = ROOT / "_对话与产物" / "模型" / "gen300"
REAL_DIR = ROOT / "_对话与产物" / "模型" / "real300" / "512"
EXE = HERE / "dist" / "ShenYingGuard" / "ShenYingGuard.exe"

# (标签, 图片, 期望状态, 离线分数)
PAIRS = [
    ("g233", GEN_DIR / "g233_p5_beard.png", "suspected", 14.273),
    ("r131", REAL_DIR / "r131_04.png", "clear", -6.557),
]


def token() -> str:
    sec = (HERE / "secrets.bat").read_text(encoding="gbk", errors="ignore")
    m = re.search(r'set\s+"?SHENYING_TOKEN=([^\s"]+)', sec)
    return m.group(1) if m else ""


def kill_all() -> None:
    """收工：客户端用 taskkill，靶子进程按命令行匹配（wmic 在 Win11 已移除）。"""
    subprocess.run(["taskkill", "/F", "/IM", "ShenYingGuard.exe"],
                   capture_output=True, text=True)
    ps = ("Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
          "Where-Object { $_.CommandLine -match 'show_image|play_video_window' } | "
          "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }")
    subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                   capture_output=True, text=True)


def sessions() -> dict:
    req = urllib.request.Request("http://127.0.0.1:8000/api/sessions",
                                 headers={"X-API-Key": token()})
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.load(r)


def generated_tail(n: int = 3) -> list[str]:
    log = OUT / "svc_ours.log"
    if not log.exists():
        return []
    lines = log.read_text(encoding="utf-8", errors="ignore").splitlines()
    hits = [ln for ln in lines if "[generated]" in ln]
    return hits[-n:]


def grab_client() -> Path | None:
    ps = ("$p=Get-Process ShenYingGuard -ErrorAction SilentlyContinue | "
          "Where-Object {$_.MainWindowTitle -ne ''} | Select-Object -First 1; "
          "if ($p) { $p.MainWindowHandle } else { 0 }")
    out = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                         capture_output=True, text=True).stdout.strip()
    if not out.isdigit() or int(out) == 0:
        return None
    dst = OUT / f"demo_pair_{CUR}.png"
    r = subprocess.run([PY, str(HERE / "tools" / "grab_window.py"),
                        "--hwnd", out, "--out", str(dst)],
                       capture_output=True, text=True, cwd=str(HERE))
    return dst if dst.exists() else None


CUR = ""


def run_one(tag: str, img: Path, want: str, off: float, seconds: int = 60) -> dict:
    global CUR
    CUR = tag
    if not img.exists():
        return {"tag": tag, "error": f"素材不存在：{img}"}
    title = f"SY-PAIR-{tag}"
    kill_all()
    time.sleep(1.5)

    subprocess.Popen([PY, str(HERE / "tools" / "show_image.py"), "--image", str(img),
                      "--windowed", "720", "--motion", "--title", title],
                     cwd=str(HERE),
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(3)
    subprocess.Popen([str(EXE), "--title", title, "--i-consent", "--autostart"],
                     cwd=str(EXE.parent),
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    t0 = time.time()
    last = None
    while time.time() - t0 < seconds:
        time.sleep(5)
        try:
            rows = sessions()
            k = (rows.get("live") or rows.get("recent") or [None])[0]
            if k:
                last = k
        except Exception as e:  # noqa: BLE001
            print(f"  （读会话失败 {type(e).__name__}）")

    shot = grab_client()
    gen = generated_tail(3)
    res = {"tag": tag, "want": want, "offline": off,
           "shot": shot.name if shot else None, "generated": gen}
    if last:
        r = last.get("recheck") or {}
        res.update({
            "seconds": round(last.get("duration_s", 0), 1),
            "face_frames": last.get("face_frames"),
            "face_fps": last.get("face_fps"),
            "grades": last.get("grades"),
            "sharpened": last.get("sharpened_frames"),
            "no_result": last.get("faces_no_result"),
            "recheck_runs": r.get("runs"), "recheck_ok": r.get("ok"),
            "recheck_invalid": r.get("invalid"), "p50_ms": r.get("latency_p50_ms"),
        })
    kill_all()
    return res


def main() -> int:
    if not EXE.exists():
        print(f"[FAIL] 没有客户端：{EXE}")
        return 1
    try:
        live = sessions().get("live") or []
        if not live:
            print("[警告] 8000 上没有活动会话（若刚启动服务端属正常）")
    except Exception as e:  # noqa: BLE001
        print(f"[FAIL] 服务端不可用：{e}")
        return 1

    results = []
    for tag, img, want, off in PAIRS:
        print(f"\n=== {tag}（期望 {want}，离线 {off:+.2f}）===")
        r = run_one(tag, img, want, off)
        results.append(r)
        print(json.dumps(r, ensure_ascii=False, indent=2))

    print("\n=== 汇总 ===")
    ok = True
    for r in results:
        if r.get("error"):
            print(f"{r['tag']}: {r['error']}")
            ok = False
            continue
        # 从日志里抠最新的 state 与分数
        st = sc = None
        for ln in reversed(r.get("generated") or []):
            m = re.search(r"score=(-?[\d.]+) state=(\w+)", ln)
            if m:
                sc, st = float(m.group(1)), m.group(2)
                break
        hit = (st == r["want"]) if st else False
        delta = (sc - r["offline"]) if (sc is not None) else None
        print(f"{r['tag']}: 界面 state={st} score={sc} 期望={r['want']} "
              f"偏差={'—' if delta is None else f'{delta:+.2f}'} "
              f"发帧={r.get('face_frames')} 无结果={r.get('no_result')} "
              f"复核={r.get('recheck_ok')}/{r.get('recheck_runs')} "
              f"p50={r.get('p50_ms')} → {'✓' if hit else '✗'}")
        ok = ok and hit and (delta is None or abs(delta) <= 3.0)

    (OUT / "demo_pair_report.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n明细 → {OUT / 'demo_pair_report.json'}")
    print("[OK] 主对跑通" if ok else "[WARN] 有不一致项，见上表")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
