# -*- coding: utf-8 -*-
"""球「听到危险话术 → 唤起监控台 → 自动开始检测」的离线单测。

不连服务、不点窗口：把 `_http_json` / `open_console` 换掉，只看决策与调用参数。
跑法：python 素材与源码\\tools\\test_ball_autoreact.py
"""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve()
SRC = HERE.parent.parent if HERE.parent.name == "tools" else HERE.parent
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import tools.ball_state_host as bsh  # noqa: E402

fails: list[str] = []
calls: list[tuple[str, dict | None]] = []


class FakeBall:
    def __init__(self) -> None:
        self.toasts: list[str] = []

    def toast(self, text: str) -> None:
        self.toasts.append(str(text))


WINDOWS_TWO = {"windows": [
    {"hwnd": 133720, "title": "底层 · DualGuard", "exe": "electron.exe", "width": 1586, "height": 992, "meeting": False},
    {"hwnd": 265570, "title": "DGBall", "exe": "python.exe", "width": 52, "height": 52, "meeting": False},
    {"hwnd": 463686, "title": "蒸汽机车的快速会议", "exe": "wemeetapp.exe", "width": 1022, "height": 788, "meeting": True},
    {"hwnd": 2168, "title": "IMG_0001.JPG", "exe": "ApplicationFrameHost.exe", "width": 916, "height": 1408, "meeting": False},
]}
WINDOWS_NONE = {"windows": [
    {"hwnd": 133720, "title": "底层 · DualGuard", "exe": "electron.exe", "width": 1586, "height": 992, "meeting": False},
]}


def check(name: str, cond: bool, extra: str = "") -> None:
    print(("  PASS  " if cond else "  FAIL  ") + name + (("   " + extra) if extra else ""))
    if not cond:
        fails.append(name)


def fake_http(url: str, data: dict | None = None, timeout: float = 4.0):
    calls.append((url, data))
    if url.endswith("/capture/windows"):
        return fake_http.windows          # type: ignore[attr-defined]
    if url.endswith("/capture/state"):
        return fake_http.state            # type: ignore[attr-defined]
    if url.endswith("/capture/start"):
        return {"ok": True, "state": {"running": True, "hwnd": (data or {}).get("hwnd")}}
    return {}


class NoThread:
    """把后台线程换成同步执行，测试才是确定的。"""

    def __init__(self, target=None, args=(), daemon=None, **_kw):
        self._t, self._a = target, args

    def start(self):
        self._t(*self._a)


def reset(state: dict, windows: dict, running: bool = False):
    calls.clear()
    bsh._http_json = fake_http                     # type: ignore[assignment]
    fake_http.windows = windows                    # type: ignore[attr-defined]
    fake_http.state = {"running": running}         # type: ignore[attr-defined]
    bsh.threading.Thread = NoThread                # type: ignore[assignment]
    bsh.open_console = lambda ball: "监控台已切到前台"   # type: ignore[assignment]
    bsh._auto_last["t"] = 0.0
    bsh._auto_last["rx"] = None
    return state


def ev(scam: str = "danger", rx: float = 100.0, status: str = "alert") -> dict:
    return {"status": status, "message": "这句话像是冒充客服", "message_level": "danger",
            "received_at": rx,
            "evidence": {"scam_level": scam, "scam_rule": "R2", "scam_text": "把卡号报一下"}}


print("== 1. 窗口筛选：认 meeting 标记、排掉自己的壳和球 ==")
reset(ev(), WINDOWS_TWO)
w = bsh._meeting_window()
check("选中会议窗口", bool(w) and w["hwnd"] == 463686, str(w and w.get("title")))

print("== 2. 没有会议窗口时返回 None ==")
reset(ev(), WINDOWS_NONE)
check("None", bsh._meeting_window() is None)

print("== 3. 只认 alert + danger ==")
ball = FakeBall()
reset(ev(scam="warn"), WINDOWS_TWO)
bsh._auto_react(ball, ev(scam="warn"))
check("warn 不联动", not ball.toasts and not calls)
reset(ev(status="listening"), WINDOWS_TWO)
bsh._auto_react(ball, ev(status="listening"))
check("listening 不联动", not ball.toasts and not calls)

print("== 4. danger 时：唤起 + 启动采集 ==")
ball = FakeBall()
reset(ev(), WINDOWS_TWO)
bsh._auto_react(ball, ev())
urls = [u.rsplit("/", 1)[-1] for u, _ in calls]
check("先查采集状态", urls[:1] == ["state"], str(urls))
check("再列窗口", "windows" in urls, str(urls))
start = [d for u, d in calls if u.endswith("/capture/start")]
check("调了 /capture/start", len(start) == 1, str(start))
check("目标 hwnd 正确", bool(start) and start[0].get("hwnd") == 463686, str(start))
check("气泡说了已开始检测", any("已开始检测" in t for t in ball.toasts), str(ball.toasts))

print("== 5. 同一条事件只联动一次（轮询 0.7 秒一次不再重复）==")
ball = FakeBall()
reset(ev(rx=200.0), WINDOWS_TWO)
bsh._auto_react(ball, ev(rx=200.0))
n1 = len(calls)
bsh._auto_react(ball, ev(rx=200.0))
check("第二次同 received_at 不重复", len(calls) == n1, f"{n1} -> {len(calls)}")

print("== 6. 已经在采集就不再启动 ==")
ball = FakeBall()
reset(ev(rx=300.0), WINDOWS_TWO, running=True)
bsh._auto_react(ball, ev(rx=300.0))
check("没调 /capture/start", not [u for u, _ in calls if u.endswith("/capture/start")], str(calls))
check("气泡说已在采集", any("已在采集" in t for t in ball.toasts), str(ball.toasts))

print("== 7. 冷却期内换了事件也不联动 ==")
ball = FakeBall()
reset(ev(rx=400.0), WINDOWS_TWO)
bsh._auto_react(ball, ev(rx=400.0))
n = len(calls)
bsh._auto_react(ball, ev(rx=401.0))
check("冷却期内跳过", len(calls) == n, f"{n} -> {len(calls)}")

print()
print(f"结论：{'PASS' if not fails else 'FAIL'}")
if fails:
    print("失败用例：" + "、".join(fails))
sys.exit(0 if not fails else 1)
