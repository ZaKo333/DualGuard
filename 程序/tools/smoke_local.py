# -*- coding: utf-8 -*-
"""本地端到端冒烟：一条命令验证"整条链路能不能在本机跑通"。

不测准确率（那是 baseline_run 的事），只测**流程**：

  服务起来了吗 → 上游可用吗 → 采集出帧了吗 → 复核出结论了吗 → 证据字段在吗

为什么要有它：这套东西有 3 个进程、3 套端口、1 个壳、若干配置档案，
"跑通了"这三个字每次都要人工点一遍太贵，而且很容易漏掉某一环。

12-11 改：客户端早就是 Electron 壳了，采集走 `程序\\tools\\capture_host.py`（:8770），
本脚本不再去找已退役的 `dist\\ShenYingGuard\\ShenYingGuard.exe`（三方测试 P1-6）。

用法：
  python tools\\smoke_local.py                 # 标准冒烟（用合成靶子窗当采集源）
  python tools\\smoke_local.py --title Hrgge    # 用真实会议窗
  python tools\\smoke_local.py --with-audio     # 顺带播一段 wav 验证音频链路
  python tools\\smoke_local.py --seconds 45     # 采集时长
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

OUT = ROOT / "out"
# 服务端日志有两个来源：`svc_host.py`（03-启动服务）写 svc_ours.log，
# `DualGuard.exe`（02-一键启动）写 launcher_server.log。只认前者会假红（第四轮 P1-3）。
SERVER_LOGS = [OUT / "svc_ours.log", OUT / "launcher_server.log"]


def server_log() -> Path:
    """挑存在且最新的那个；都没有就返回第一个（调用方 tail() 会得到空串）。"""
    have = [p for p in SERVER_LOGS if p.exists()]
    return max(have, key=lambda p: p.stat().st_mtime) if have else SERVER_LOGS[0]
CAPTURE_URL = "http://127.0.0.1:8770"

results: list[tuple[bool, str, str]] = []


def check(ok: bool, name: str, detail: str = "") -> bool:
    results.append((bool(ok), name, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail else ""))
    return bool(ok)


def read_secret(name: str) -> str:
    """从 secrets.bat 读一个变量（gbk 编码，别用 utf-8 读，会乱码）。"""
    p = ROOT / "secrets.bat"
    if not p.exists():
        return ""
    txt = p.read_text(encoding="gbk", errors="replace")
    m = re.search(rf'set\s+"{name}=([^"]*)"', txt)
    return m.group(1) if m else ""


def http_json(path: str, token: str, timeout: float = 5.0) -> dict | None:
    req = urllib.request.Request(f"http://127.0.0.1:8000{path}")
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("X-API-Key", token)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except (urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError,
            TimeoutError, OSError):      # 服务端堵住时抛的是裸 TimeoutError（第五轮 N7）
        return None


def cap_json(path: str, body: dict | None = None, timeout: float = 10.0) -> dict | None:
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(CAPTURE_URL + path, data=data)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except (urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError):
        return None


def port_listening(port: int) -> bool:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.4)
        return s.connect_ex(("127.0.0.1", port)) == 0


def ensure_services(py: str) -> bool:
    """端口不在就把服务拉起来，最多等 120 秒。"""
    if port_listening(8000) and port_listening(20091):
        check(True, "服务已在运行（8000 + 20091 均监听）")
        return True
    print("[..] 端口未就绪，启动 svc_host（单窗口服务台）…")
    creationflags = 0x08000000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW
    subprocess.Popen([py, str(ROOT / "tools" / "svc_host.py")],
                     cwd=str(ROOT), creationflags=creationflags,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(60):
        if port_listening(8000) and port_listening(20091):
            check(True, "服务自启成功（120s 内就绪）")
            return True
        time.sleep(2)
    return check(False, "服务自启", "等了 120 秒仍未就绪，看 out\\svc_*.log")


def _window_exists(needle: str) -> bool:
    """EnumWindows 找标题里含 needle 的可见窗口（P1-3：不能只看 Popen 返回）。"""
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        hit = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
        def _cb(hwnd, _):
            if not user32.IsWindowVisible(hwnd):
                return True
            n = user32.GetWindowTextLengthW(hwnd)
            if n <= 0:
                return True
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            if needle.lower() in (buf.value or "").lower():
                hit.append(buf.value)
                return False
            return True

        user32.EnumWindows(_cb, 0)
        return bool(hit)
    except Exception:  # noqa: BLE001
        return False


def ensure_target(title: str) -> str:
    """保证有一个可抓的采集源；返回实际用的标题关键词（空串 = 没造出来）。"""
    if not title.upper().startswith("SY-SMOKE"):
        return title
    py = sys.executable
    subprocess.Popen([py, str(ROOT / "tools" / "make_face_window.py"),
                      "--seconds", "300", "--title", "SY-SMOKE-靶子"],
                     cwd=str(ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(20):          # 最多等 10 秒，Tk 在冷启动时偶尔要 3~4 秒
        if _window_exists("SY-SMOKE-靶子"):
            check(True, "合成靶子窗已启动（窗口已出现）", "SY-SMOKE-靶子")
            return "SY-SMOKE"
        time.sleep(0.5)
    check(False, "合成靶子窗起不来", "make_face_window.py 没出窗口（看上面 Tk 的报错）")
    return ""


def tail(path: Path, n: int = 400) -> str:
    if not path.exists():
        return ""
    with path.open("r", encoding="utf-8", errors="replace") as f:
        return "".join(f.readlines()[-n:])


def pick_window(title: str) -> dict | None:
    """按标题关键词挑一个窗口；挑不到就退成 meeting → 第一个。"""
    data = cap_json("/capture/windows") or {}
    wins = data.get("windows") or []
    if not wins:
        return None
    key = (title or "").lower()
    if key:            # 有关键词就按关键词找（老版本把 sy-smoke 排除了，自己造的靶子窗永远抓不到）
        for w in wins:
            if key in str(w.get("title") or "").lower():
                return w
    for w in wins:
        if w.get("kind") == "meeting":
            return w
    return wins[0]


def frames_sent() -> int:
    st = cap_json("/capture/state") or {}
    lines = " ".join(st.get("log_tail") or [])
    m = re.findall(r"发帧 (\d+)", lines)
    return max((int(x) for x in m), default=0)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--title", default="SY-SMOKE", help="采集目标窗口标题关键词")
    ap.add_argument("--seconds", type=int, default=32)
    ap.add_argument("--with-audio", action="store_true")
    args = ap.parse_args()

    t_start = time.time()
    py = sys.executable
    token = read_secret("SHENYING_TOKEN")
    if not check(bool(token), "读到访问令牌", "secrets.bat: SHENYING_TOKEN"):
        return 2

    if not ensure_services(py):
        return 2

    info = http_json("/api/model-info", token)
    face = (info or {}).get("face") or {}
    audio = (info or {}).get("audio") or {}
    fusion = (info or {}).get("fusion") or {}
    check(bool(info), "服务端 /api/model-info 可访问")
    # 字段就在 face/audio 顶层（`face.recheck.available` 那个形状是旧版，别照抄）
    check(face.get("backend") == "recheck", "人脸后端 = recheck", str(face.get("backend")))
    check(bool(face.get("available")), "人脸复核器可用（真打上游）", str(face.get("reason"))[:60])
    check(bool(audio.get("available")), "音频复核器可用",
          str((audio.get("config") or {}).get("url")))
    check(bool(fusion), "融合参数已下发",
          f"enter={fusion.get('enter_p')} exit={fusion.get('exit_p')} "
          f"audio_ai={fusion.get('audio_ai_threshold')}")

    title = ensure_target(args.title)
    if not title:
        print("[SKIP] 靶子窗没起来，本次冒烟跳过采集判定（先修 Tk / 或换 --title 指真窗口）")
        return 2
    if not check(port_listening(8770), "采集口 :8770 在监听",
                 "没起就先跑 02-一键启动.bat / 03-启动服务.bat"):
        return 2
    win = pick_window(title)
    if not check(bool(win), "找到可采集的窗口", json.dumps(win or {}, ensure_ascii=False)[:80]):
        return 2
    start = cap_json("/capture/start", {"hwnd": int(win["hwnd"])}) or {}
    check(bool(start.get("ok")), "采集已启动",
          f"{win.get('kind')} {str(win.get('title'))[:24]} hwnd={win.get('hwnd')}")
    print(f"[..] 采集 {args.seconds} 秒…")
    if args.with_audio:
        wav = OUT / "speech_real_16k.wav"
        if wav.exists():
            subprocess.Popen([py, "-c",
                              "import winsound,sys;winsound.PlaySound(sys.argv[1], winsound.SND_FILENAME)",
                              str(wav)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            check(True, "已播放 wav（走回环）", wav.name)
        else:
            check(False, "找音频夹具", str(wav))
    time.sleep(max(8, args.seconds))

    check(frames_sent() > 0, "采集端在发帧", f"发帧 {frames_sent()}")

    # 判定"链路通了"看**服务端日志**：客户端 UI 的那几行写在窗口里、不进 log 文件。
    ours = tail(server_log(), 40000)
    spsl = re.findall(r"\[spsl\][^\n]+", ours)
    check(bool(spsl), "服务端在跑人脸复核（有 [spsl] 输出）",
          (spsl[-1][:80] if spsl else "—"))

    sess = http_json("/api/sessions", token) or {}
    live = sess.get("live") or []
    check(bool(live), "有活跃会话", (live[0].get("sid") if live else "—"))
    if live:
        s0 = live[0]
        rc = s0.get("recheck") or {}
        check(int(rc.get("runs") or 0) > 0, "复核器真的跑过（runs>0）",
              f"runs={rc.get('runs')} ok={rc.get('ok')} p50={rc.get('latency_p50_ms')}ms")
        check(int(s0.get("face_frames") or 0) > 0, "人脸帧在传",
              f"{s0.get('face_frames')} 帧 / {s0.get('face_fps')} fps / {s0.get('kbps_in')} kbps")
        check(int(s0.get("contract_errors") or 0) == 0, "契约零错误",
              f"errors={s0.get('contract_errors')}")
    audios = re.findall(r"\[audio\][^\n]+", ours)
    if args.with_audio:
        check(bool(audios), "音频复核有输出（--with-audio）",
              (audios[-1][:70] if audios else "—"))
    else:
        check(True, "音频链路（未播放音频，跳过判定）",
              (audios[-1][:50] if audios else "本次无音频"))

    cap_json("/capture/stop", {})

    ok = sum(1 for r in results if r[0])
    print("\n" + "=" * 60)
    print(f"{'本地链路打通' if ok == len(results) else '有环节没通'}　{ok}/{len(results)} 通过　"
          f"用时 {time.time() - t_start:.0f}s")
    for good, name, detail in results:
        if not good:
            print(f"  [FAIL] {name} —— {detail}")
    print("=" * 60)
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
