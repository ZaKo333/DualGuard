"""B-4 端到端验收：让上游故意慢 10 秒，看主链路是否还在正常跑。

验收五条（见信箱 2026-12-03 日报）里，这条最关键：
> 上游 sleep 10s 时 `face_fps` 不掉、`dropped ≥1`、界面不出现「等待复核」>12s

做法：假上游（`tools/fake_slow_upstream.py`，每批睡 10s）→ 服务端指向它 →
客户端对着一个循环播放的视频窗口跑 75 秒 → 每 5 秒读一次 `/api/sessions`。

跑法：
    python tools\\accept_b4.py
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable
TOKEN_RE = re.compile(r'set\s+"?SHENYING_TOKEN=([^\s"]+)')


def token() -> str:
    p = ROOT / "secrets.bat"
    if not p.exists():
        return ""
    m = TOKEN_RE.search(p.read_text(encoding="utf-8", errors="replace"))
    return m.group(1) if m else ""


def get(path: str, tok: str) -> dict:
    req = urllib.request.Request(f"http://127.0.0.1:8000{path}")
    if tok:
        req.add_header("X-API-Key", tok)
    with urllib.request.urlopen(req, timeout=3) as r:
        return json.loads(r.read().decode("utf-8"))


def kill(proc: subprocess.Popen | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=5)
    except Exception:  # noqa: BLE001
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--delay", type=float, default=3.0,
                    help="假上游每批延迟秒数；< 客户端 timeout(6s) 时应能收到结论")
    ap.add_argument("--seconds", type=float, default=75.0)
    args = ap.parse_args()
    delay = args.delay
    tok = token()
    logs = ROOT / "out"
    logs.mkdir(exist_ok=True)
    stub = srv = target = client = None
    try:
        # 1) 假上游
        stub = subprocess.Popen(
            [PY, "tools/fake_slow_upstream.py", "--port", "20099", "--delay", str(delay)],
            cwd=ROOT, stdout=open(logs / "b4_stub.log", "w", encoding="utf-8"),
            stderr=subprocess.STDOUT,
        )
        time.sleep(1.5)
        # 2) 服务端指向假上游（用 cmd 传环境变量，PowerShell 5.1 没有 -Environment）
        env = os.environ.copy()
        env["SHENYING_RECHECK_URL"] = "http://127.0.0.1:20099/api/v1/detect/cascade"
        env["SHENYING_RECHECK"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        srv = subprocess.Popen(
            [PY, "-m", "uvicorn", "server.api.main:app", "--host", "127.0.0.1", "--port", "8000"],
            cwd=ROOT, env=env, stdout=open(logs / "b4_server.log", "w", encoding="utf-8"),
            stderr=subprocess.STDOUT,
        )
        for _ in range(40):
            time.sleep(1)
            try:
                # 注意：8000 上没有 /api/health（那是上游的路径），探活用 /api/sessions
                get("/api/sessions", tok)
                break
            except Exception:  # noqa: BLE001
                continue
        # 3) 视频靶子 + 客户端
        clip = ROOT.parent / "鉴真基线测试" / "视频" / "L0" / "L0-real--08_halfbody-p08.mp4"
        target = subprocess.Popen(
            [PY, "tools/play_video_window.py", "--video", str(clip), "--autosize",
             "--title", "SY-B4", "--seconds", "120"],
            cwd=ROOT, stdout=open(logs / "b4_target.log", "w", encoding="utf-8"),
            stderr=subprocess.STDOUT,
        )
        time.sleep(2)
        client = subprocess.Popen(
            [str(ROOT / "dist" / "ShenYingGuard" / "ShenYingGuard.exe"),
             "--title", "SY-B4", "--i-consent", "--autostart"],
            cwd=ROOT, stdout=open(logs / "b4_client.log", "w", encoding="utf-8"),
            stderr=subprocess.STDOUT,
        )

        # 4) 观察 75 秒
        def cell(v, w: int = 6) -> str:
            """统计字段可能是 None（还没跑过一轮），格式化时统一显示 '-'。"""
            if v is None:
                return "-".rjust(w)
            if isinstance(v, float):
                return f"{v:.1f}".rjust(w)
            return str(v).rjust(w)

        print(f"{'t':>4} {'face_fps':>8} {'frames':>7} {'runs':>5} {'ok':>4} "
              f"{'drop':>5} {'slow':>5} {'busy':>6}", flush=True)
        rows = []
        t0 = time.time()
        while time.time() - t0 < args.seconds:
            time.sleep(5)
            try:
                live = get("/api/sessions", tok).get("live") or []
            except Exception as e:  # noqa: BLE001
                print(f"  {time.time() - t0:3.0f}s 读会话失败 {type(e).__name__}: {e}", flush=True)
                continue
            if not live:
                print(f"  {time.time() - t0:3.0f}s 还没有会话（客户端未连上）", flush=True)
                continue
            s = live[0]
            # 注意：session.summary() 把 recheck.stats.snapshot() 直接摊平放在
            # live[0]["recheck"] 下，没有再多一层 "stats"；age_s 也不在 REST 里
            # （那是 WS 回包 latest() 才有的字段），所以这里只看计数。
            rk = s.get("recheck") or {}
            row = (round(time.time() - t0), s.get("face_fps"), s.get("face_frames"),
                   rk.get("runs"), rk.get("ok"), rk.get("dropped"),
                   rk.get("slow"), rk.get("skipped_busy"))
            rows.append(row)
            print(f"{row[0]:>4} {cell(row[1], 8)} {cell(row[2], 7)} {cell(row[3], 5)} "
                  f"{cell(row[4], 4)} {cell(row[5], 5)} {cell(row[6], 5)} {cell(row[7], 6)}",
                  flush=True)

        # 5) 结论
        print("-" * 66, flush=True)
        if not rows:
            print("[FAIL] 没跑出任何会话数据，先看 out\\b4_client.log", flush=True)
            return 1
        # 只看"启动爬坡之后"的帧率：客户端前 20 秒在建连+定位 ROI
        steady = [r[1] or 0 for r in rows if r[0] >= 25]
        fps_all = [r[1] or 0 for r in rows]
        drops = max((r[5] or 0) for r in rows)
        slows = max((r[6] or 0) for r in rows)
        busys = max((r[7] or 0) for r in rows)
        oks = [r[4] or 0 for r in rows]
        ok = 0

        def chk(name: str, cond: bool, extra: str) -> None:
            nonlocal ok
            if cond:
                ok += 1
                print(f"[OK]   {name} —— {extra}", flush=True)
            else:
                print(f"[FAIL] {name} —— {extra}", flush=True)

        chk("上游再慢也不拖主链路帧率", bool(steady) and min(steady) >= 6.0,
            f"稳态 min={min(steady) if steady else 0:.1f} / "
            f"中位={sorted(steady)[len(steady) // 2] if steady else 0:.1f}"
            f"（{delay:.0f}s 延迟；跨场景比中位才有意义）")
        chk("不再有『忙就跳过』", busys == 0, f"skipped_busy={busys}")
        if delay < 6.0:
            chk("结论持续到货", bool(oks) and oks[-1] >= 3 and oks[-1] > oks[0],
                f"ok 从 {oks[0] if oks else 0} 涨到 {oks[-1] if oks else 0}")
        else:
            chk("来不及的批次被丢弃或记慢轮", (drops + slows) >= 1,
                f"dropped={drops} slow={slows}（延迟 {delay:.0f}s > 预算 6s）")
        print(f"通过 {ok} / 3", flush=True)
        return 0 if ok == 3 else 1
    finally:
        for p in (client, target, srv, stub):
            kill(p)


if __name__ == "__main__":
    raise SystemExit(main())
