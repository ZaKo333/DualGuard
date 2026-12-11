"""四号那 11 张界面截图没交，我自己出——跑一遍真机链路，把每一张的
「界面显示」与「离线基准」摆在一起对账。

为什么这么做：对账要的从来不是截图本身，而是"界面上的数字与离线算的数字一致"。
截图只是证据的外壳。所以这个脚本直接产出两样东西：
  1. `out/ui_shots/<id>.png`   —— 真机界面截图（证据）
  2. `out/reconcile_ui.csv`    —— 逐条对账表（结论）

对账规则（三条，写死在这里避免以后有人放宽）：
  ① **状态必须一致**：界面 suspected/clear/not_supported ←→ 离线同值。
  ② **分数容差 ±3.0**：界面走的是"客户端 JPEG q75 + 384 上限 + 可能锐化"，
     离线是原生尺寸直读，两者本就不是同一个数。超出 3 分才算问题。
  ③ **不比 patch_px**：客户端把补丁钉在 384，离线是原生 279~512。
     拿 patch_px 不等当 bug 是错的方向，所以只记录、不判失败。

用法（服务端 8000/20091 需在听）：
    python tools/ui_shot_audit.py                # 全 12 条
    python tools/ui_shot_audit.py --only g233 r017
    python tools/ui_shot_audit.py --wait 30      # 每条等多久
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
ROOT = HERE.parent
PICK = ROOT / "鉴真基线测试" / "结果" / "验收" / "演示素材清单.csv"
GEN_DIR = ROOT / "模型资源" / "gen300"
REAL_DIR = ROOT / "模型资源" / "real300" / "512"
SHOT_DIR = HERE / "out" / "ui_shots"
OUT_CSV = HERE / "out" / "reconcile_ui.csv"
SERVER_LOG = HERE / "out" / "svc_ours.log"
EXE = HERE / "dist" / "ShenYingGuard" / "ShenYingGuard.exe"
PY = sys.executable

GEN_RE = re.compile(
    r"\[generated\] seq=(\d+) score=(-?[\d.]+) state=(\w+) patch_px=(\d+)"
    r" lap_var=([\d.]+) ms=([\d.]+) mode=(\w+) thr=([\d.]+)"
)


def _token() -> str:
    """从 secrets.bat 读 SHENYING_TOKEN（gbk 编码，正则取值）。"""
    p = HERE / "secrets.bat"
    if not p.exists():
        return ""
    m = re.search(r'set\s+"?SHENYING_TOKEN=([^\s"]+)',
                  p.read_text(encoding="gbk", errors="ignore"))
    return m.group(1) if m else ""


class ViewWatcher:
    """连 /ws/view，把最新一帧里的 `generated` 记下来。

    这就是前端看到的同一份数据（`/ws/view` 推的是融合后的完整帧字典），
    所以拿它当"界面显示"的代理，比解析服务端日志更可靠——打包版服务的
    stdout 在 uvicorn 起来后不再落盘。
    """

    def __init__(self, url: str | None = None):
        self.url = url or f"ws://127.0.0.1:8000/ws/view?token={_token()}"
        self._thread = None
        self._stop = False
        self._lock = __import__("threading").Lock()
        self._last = None

    def start(self) -> None:
        import threading

        def loop():
            import asyncio

            import websockets

            async def run():
                try:
                    async with websockets.connect(self.url, open_timeout=5) as ws:
                        while not self._stop:
                            try:
                                raw = await asyncio.wait_for(ws.recv(), timeout=1.0)
                            except asyncio.TimeoutError:
                                continue
                            except Exception:
                                return
                            try:
                                msg = json.loads(raw)
                            except Exception:
                                continue
                            g = msg.get("generated")
                            if isinstance(g, dict) and g.get("score") is not None:
                                with self._lock:
                                    self._last = dict(g)
                except Exception:
                    return

            try:
                asyncio.run(run())
            except Exception:
                pass

        self._stop = False
        self._thread = threading.Thread(target=loop, daemon=True, name="view-watcher")
        self._thread.start()

    def latest(self):
        with self._lock:
            return dict(self._last) if self._last else None

    def stop(self) -> None:
        self._stop = True


def picked_rows():
    with PICK.open(encoding="utf-8-sig", newline="") as f:
        return [r for r in csv.DictReader(f) if r.get("picked") == "yes"]


def image_of(row) -> Path:
    name = row["file"]
    return (GEN_DIR if row["kind"] == "gen" else REAL_DIR) / name


def log_size() -> int:
    return SERVER_LOG.stat().st_size if SERVER_LOG.exists() else 0


def tail_since(offset: int) -> str:
    if not SERVER_LOG.exists():
        return ""
    with SERVER_LOG.open("rb") as f:
        f.seek(offset)
        return f.read().decode("utf-8", "ignore")


def kill(proc) -> None:
    if proc is None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=8)
    except Exception:
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           capture_output=True)
        except Exception:
            pass


def run_one(row, wait_s: float, base_hwnd_guard: float = 6.0, windowed: int = 720):
    """播一张图 → 起客户端 → 等 → 从 /ws/view 收分数与截图。返回一条记录。

    为什么不读服务端日志：打包版服务的 stdout 在 uvicorn 起来后就不再落盘了
    （启动那 878 字节之后一个字节都没有，`[recheck]`/`[generated]` 全丢）。
    而 `/ws/view` 推的就是前端看到的那份数据——用它反而更贴近"界面上显示什么"。
    """
    name = row["file"]
    sid = name.split("_")[0]
    img = image_of(row)
    if not img.exists():
        return {"id": sid, "file": name, "error": f"缺图 {img}"}

    watcher = None
    offset = log_size()
    target = subprocess.Popen(
        [PY, str(HERE / "tools" / "show_image.py"), "--image", str(img),
         "--seconds", str(wait_s + 25), "--title", "SY-REC",
         "--windowed", str(windowed),
         "--motion"],
        cwd=str(HERE), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    time.sleep(base_hwnd_guard)
    client = subprocess.Popen(
        [str(EXE), "--title", "SY-REC", "--i-consent", "--autostart"],
        cwd=str(HERE), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    shot = SHOT_DIR / f"{sid}.png"
    best = None
    try:
        deadline = time.time() + wait_s
        while time.time() < deadline:
            time.sleep(3.0)
            hits = GEN_RE.findall(tail_since(offset))
            if hits:
                best = hits[-1]
            if best and not shot.exists():
                time.sleep(5.0)          # 让界面从"等待复核"走到有分数
                grab_client(shot)
        if not shot.exists():
            grab_client(shot)
    finally:
        kill(client)
        kill(target)
        time.sleep(1.5)
    if best is None:
        hits = GEN_RE.findall(tail_since(offset))
        best = hits[-1] if hits else None

    rec = {"id": sid, "file": name, "kind": row["kind"],
           "off_score": float(row["score"]), "off_state": row["state"],
           "off_patch_px": int(float(row["patch_px"])),
           "shot": str(shot.relative_to(HERE)) if shot.exists() else "",
           "ui_score": "", "ui_state": "", "ui_patch_px": "", "ui_thr": "",
           "ui_ms": ""}
    if best:
        rec.update(ui_score=float(best[1]), ui_state=best[2],
                   ui_patch_px=int(best[3]), ui_thr=float(best[7]),
                   ui_ms=float(best[5]))
    else:
        rec["error"] = "等不到 [generated]（闸门挡了 / 没检到脸 / 上游慢）"
    return rec


def grab_client(path: Path) -> None:
    """把我们客户端的窗口截下来。拿 hwnd 用 win32，截图复用 tools/grab_window.py。"""
    try:
        import ctypes
        import ctypes.wintypes as wt

        u = ctypes.windll.user32
        found = []

        @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
        def cb(h, _l):
            n = u.GetWindowTextLengthW(h)
            if n:
                b = ctypes.create_unicode_buffer(n + 1)
                u.GetWindowTextW(h, b, n + 1)
                if "声影鉴真" in b.value:
                    found.append(h)
            return True

        u.EnumWindows(cb, 0)
        if not found:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([PY, str(HERE / "tools" / "grab_window.py"),
                        "--hwnd", str(found[0]), "--out", str(path)],
                       cwd=str(HERE), capture_output=True, timeout=30)
    except Exception:
        pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", nargs="*", default=None, help="只跑这些 id")
    ap.add_argument("--wait", type=float, default=32.0, help="每条等多久（秒）")
    ap.add_argument("--windowed", type=int, default=720,
                    help="靶子窗边长。客户端 max_width=384 会把 ROI 缩到上限内，窗越小脸越小")
    ap.add_argument("--csv", default=str(OUT_CSV))
    args = ap.parse_args()

    if not EXE.exists():
        print("[SKIP] 旧客户端（dist\\ShenYingGuard）已退役，产品包里没有它；界面是 Electron 壳，链路自检请跑 demo_ready.py / smoke_local.py")
        return 2
    rows = picked_rows()
    if args.only:
        want = {x.lower() for x in args.only}
        rows = [r for r in rows if r["file"].split("_")[0].lower() in want]
    if not rows:
        print("[FAIL] 没有要跑的素材")
        return 2

    print(f"对账 {len(rows)} 条，每条等 {args.wait:.0f}s（总计约 {len(rows)*(args.wait+10)/60:.1f} 分钟）")
    out = []
    for i, row in enumerate(rows, 1):
        sid = row["file"].split("_")[0]
        print(f"\n[{i}/{len(rows)}] {sid}  ← 离线 {row['state']} {float(row['score']):.2f}", flush=True)
        rec = run_one(row, args.wait, windowed=args.windowed)
        out.append(rec)
        if rec.get("error"):
            print(f"    ✗ {rec['error']}", flush=True)
        else:
            d = rec["ui_score"] - rec["off_score"]
            flag = "✓" if abs(d) <= 3.0 and rec["ui_state"] == rec["off_state"] else "✗"
            print(f"    {flag} 界面 {rec['ui_state']} {rec['ui_score']:.2f}"
                  f"（补丁 {rec['ui_patch_px']}px / thr {rec['ui_thr']:+.2f}）"
                  f"  离线 {rec['off_state']} {rec['off_score']:.2f}  差 {d:+.2f}", flush=True)

    keys = ["id", "file", "kind", "off_state", "off_score", "off_patch_px",
            "ui_state", "ui_score", "ui_patch_px", "ui_thr", "ui_ms", "shot", "error"]
    path = Path(args.csv)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys, extrasaction="ignore")
        w.writeheader()
        for r in out:
            w.writerow({k: r.get(k, "") for k in keys})
    print(f"\n对账表 → {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
