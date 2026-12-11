"""演示前自检：现场按顺序过一遍这四关，别再靠"看起来还行"。

用法：
    python tools\\demo_check.py                      # 自动找当前客户端会话
    python tools\\demo_check.py --hwnd 920554        # 指定要演示的窗口
    python tools\\demo_check.py --json out\\demo.json # 机器可读结果

它只看"能不能演示"，不做判定：
  1. 服务在不在（8000 服务端 / 20091 上游）
  2. 客户端在不在，连的是不是本机
  3. **目标窗口的脸够不够大**（<200px 时生成人脸轴根本不下结论，演示等于空跑）
  4. 复核有没有回包（有发帧没回包 = 上游堵了，现场最尴尬的一种）

退出码：全过 0；有 ❌ 1；只有 ⚠ 0（可用但会掉分）。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import socket
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OK, WARN, FAIL = "[OK]", "[!!]", "[XX]"


def _tcp(port: int, host: str = "127.0.0.1", timeout: float = 0.35) -> bool:
    s = socket.socket()
    s.settimeout(timeout)
    try:
        s.connect((host, port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def _token() -> str:
    """从 secrets.bat 里取 API 令牌（gbk 编码，别用 read_text 默认 utf-8）。"""
    p = ROOT / "secrets.bat"
    if not p.exists():
        return ""
    try:
        txt = p.read_text(encoding="gbk", errors="ignore")
    except OSError:
        return ""
    # secrets.bat 里的写法是带引号的：set "SHENYING_TOKEN=xxx"，先前的正则没吃引号，
    # 结果取到空令牌 → /api/sessions 一路 401，自检永远报"客户端没连上"。
    m = re.search(r'set\s+"?SHENYING_TOKEN=([^\s"]+)', txt, re.I)
    return m.group(1).strip() if m else ""


def _api(path: str, timeout: float = 2.0) -> dict | None:
    import urllib.request

    url = f"http://127.0.0.1:8000{path}"
    req = urllib.request.Request(url)
    tok = _token()
    if tok:
        req.add_header("X-API-Key", tok)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except Exception:  # noqa: BLE001 - 探针不该因为接口挂了抛栈
        return None


def _pick_live_session() -> dict | None:
    d = _api("/api/sessions")
    if not d:
        return None
    live = d.get("live") or []
    for s in live:
        if s.get("connected", True):
            return s
    return live[0] if live else None


def _grab(hwnd: int):
    """抓一帧 + 跑一次人脸检测，返回 (w, h, face_short_px, conf)。"""
    import numpy as np

    from client.facedet import FaceDet
    from windows_capture import WindowsCapture  # 第三方包，不是 shared 里的

    frames: list = []
    # windows_capture 的用法是 `@cap.event` 装饰器，不是构造参数——照 client/capture.py 写。
    cap = WindowsCapture(window_hwnd=int(hwnd), cursor_capture=False, minimum_update_interval=100)

    @cap.event
    def on_frame_arrived(frame, capture_control):  # noqa: ANN001, ARG001
        frames.append(frame.frame_buffer)

    @cap.event
    def on_closed():
        pass

    # cap.start() 是**阻塞**的（它自己跑消息循环），必须在后台线程里起，
    # 否则自检脚本会卡死在那儿——第一版就是这么挂住的。
    import threading
    import time

    th = threading.Thread(target=cap.start, daemon=True)
    th.start()
    try:
        t0 = time.time()
        while not frames and time.time() - t0 < 3.0:
            time.sleep(0.02)
    finally:
        try:
            cap.stop()
        except Exception:  # noqa: BLE001 - 停不掉也不该让自检崩
            pass
    if not frames:
        return 0, 0, 0, 0.0
    buf = frames[-1]
    img = np.ascontiguousarray(buf[:, :, :3])
    h, w = img.shape[:2]
    det = FaceDet(score_thr=0.6)
    boxes = det.detect(img) or []
    if not boxes:
        return w, h, 0, 0.0
    x, y, bw, bh, conf = max(boxes, key=lambda b: b[2] * b[3])
    return w, h, int(min(bw, bh)), float(conf)


def _pick_window() -> tuple[int, str]:
    """没有显式句柄时，按"会议 / 浏览器"猜一个最像演示目标的窗口。"""
    try:
        from tools.probe_windows import enum_windows  # 与界面下拉框同一份实现
    except Exception:  # noqa: BLE001
        return 0, ""
    wins = [w for w in enum_windows() if w.title.strip()]
    prefer = [w for w in wins if re.search(r"会议|WeMeet|Edge|Chrome", f"{w.title} {w.exe}", re.I)]
    pool = prefer or wins
    if not pool:
        return 0, ""
    w = max(pool, key=lambda x: x.area)
    return int(w.hwnd), f"{w.title[:40]} · {w.exe} · {w.width}x{w.height}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hwnd", type=int, default=0, help="要演示的窗口句柄；不给就用客户端当前目标")
    ap.add_argument("--json", default="", help="把结果写成 json")
    args = ap.parse_args()

    rows: list[tuple[str, str, str]] = []  # (级别, 项目, 说明)
    hard_fail = False

    def add(level: str, item: str, note: str) -> None:
        nonlocal hard_fail
        rows.append((level, item, note))
        if level == FAIL:
            hard_fail = True

    # 1. 服务 -------------------------------------------------------------
    for name, port in (("服务端", 8000), ("上游模型", 20091)):
        add(OK if _tcp(port) else FAIL, f"{name} :{port}",
            "在听" if _tcp(port) else "没起来 —— 先跑 03-启动服务.bat")

    # 2. 客户端会话 -------------------------------------------------------
    sess = _pick_live_session()
    if not sess:
        add(FAIL, "客户端会话", "查不到 —— 客户端没连上，或 /api/sessions 要令牌（检查 secrets.bat）")
        hwnd, why = args.hwnd, ""
    else:
        recheck = sess.get("recheck") or {}
        sent = int(sess.get("face_frames") or 0)
        done = int(sess.get("faces_done") or 0)
        if not sent:
            add(WARN, "客户端会话", "连上了但还没发过帧 —— 点一下「开始监测」，或画面里没人脸")
        elif not done:
            add(FAIL, "客户端会话", f"发帧 {sent} / 有结果 0 —— 上游或令牌有问题，回包全丢")
        else:
            add(OK, "客户端会话", f"发帧 {sent} / 有结果 {done}（{sess.get('face_fps', 0):.1f}fps）")
            if done * 2 < sent:
                add(WARN, "回包率", f"{done}/{sent} 偏低 —— 复核在超时（现场会一直显示等待复核）")
        add(OK if int(sess.get("sharpened_frames") or 0) else WARN, "锐化",
            f"已锐化 {int(sess.get('sharpened_frames') or 0)} 帧（<150px 会跳过，属正常）")
        # 复核器要分开看"跑了没"和"成了没"：runs>0 但 ok==0 时界面会一直"等待复核"，
        # 这在现场是致命的（观众以为程序死了），所以必须单独报，不能只打一行统计。
        rk_runs = int((recheck or {}).get("runs") or 0)
        rk_ok = int((recheck or {}).get("ok") or 0)
        rk_bad = int((recheck or {}).get("invalid") or 0)
        # B-4 之后 `timeouts` 恒 0（不再掐线程），健康口径改为：
        #   slow 占比高 = 上游偏慢；dropped>0 = 队列被顶掉（批次跟不上，会丢结论）。
        # 还按 timeouts>0 判故障的话，永远是"健康"，真出问题看不见。
        rk_slow = int((recheck or {}).get("slow") or 0)
        rk_drop = int((recheck or {}).get("dropped") or 0)
        rk_stale = int((recheck or {}).get("dropped_stale") or 0)
        slow_ratio = (rk_slow / rk_runs) if rk_runs else 0.0
        if not recheck:
            add(WARN, "复核器", "无统计（还没跑过一轮）")
        elif rk_runs and not rk_ok:
            add(WARN, "复核器",
                f"{rk_runs} 轮 0 成功（invalid {rk_bad} / slow {rk_slow} / dropped {rk_drop}）—— "
                "invalid 多是送去的人脸太小（<160px）或画面没人脸；"
                "slow 是上游比预算慢（结论仍采纳，但会晚到）；"
                "界面会一直「等待复核」")
        elif slow_ratio > 0.5 or rk_drop > 0:
            add(WARN, "复核器",
                f"{rk_runs} 轮里慢轮 {rk_slow}（{slow_ratio:.0%}）、丢弃 {rk_drop}、"
                f"跨会话作废 {rk_stale} —— 上游偏慢，结论会迟；分数仍是有效的")
        else:
            add(OK, "复核器",
                f"{rk_runs} 轮 / 成功 {rk_ok} / invalid {rk_bad} / "
                f"慢轮 {rk_slow} / 丢弃 {rk_drop} / 作废 {rk_stale}")
        hwnd, why = args.hwnd, ""
        if not hwnd:
            hwnd, why = _pick_window()

    # 3. 目标窗口的脸 -----------------------------------------------------
    if not hwnd:
        add(WARN, "目标窗口", "没有句柄，跳过人脸尺寸检查（可用 --hwnd 指定）")
    else:
        if why:
            add(OK, "目标窗口（猜的）", why + " —— 不对就用 --hwnd 指定")
        try:
            w, h, short, conf = _grab(hwnd)
        except Exception as e:  # noqa: BLE001
            w = h = short = 0
            conf = 0.0
            add(FAIL, "目标窗口", f"抓帧失败：{type(e).__name__}: {e}")
        if w:
            note = f"{w}x{h}"
            if hwnd:
                add(OK if w <= 1000 else WARN, "窗口尺寸",
                    note + ("" if w <= 1000 else " —— 太宽，抓帧会掉到 1fps 以下，建议拖窄到 ≤1000"))
            if short <= 0:
                add(FAIL, "人脸", "这一帧没检出人脸 —— 让对方开摄像头/走近，或者先把画面停在他脸上")
            else:
                patch = int(short * 1.44)
                gate_ok = patch >= 200
                add(OK if short >= 150 else WARN, "人脸大小",
                    f"{short}px（补丁≈{patch}px，置信 {conf:.2f}）")
                add(OK if gate_ok else FAIL, "生成人脸轴",
                    "补丁 ≥200px，会出结论" if gate_ok
                    else f"补丁只有 {patch}px < 200 —— 这一档**不下结论**，演示时不会出「可疑」")

    # 4. 结论 -------------------------------------------------------------
    print("=" * 66)
    for level, item, note in rows:
        print(f"{level} {item:<12} {note}")
    print("=" * 66)
    n_fail = sum(1 for r in rows if r[0] == FAIL)
    n_warn = sum(1 for r in rows if r[0] == WARN)
    if hard_fail:
        print(f"结论：还不能演示（{n_fail} 项必须先解决）")
    elif n_warn:
        print(f"结论：可以演示，但有 {n_warn} 项会掉分（见上面 [!!]）")
    else:
        print("结论：全部就绪，可以开始")

    if args.json:
        out = Path(args.json)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps([{"level": l, "item": i, "note": n} for l, i, n in rows],
                                  ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"已写 {out}")
    return 1 if hard_fail else 0


if __name__ == "__main__":
    raise SystemExit(main())
