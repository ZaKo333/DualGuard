# -*- coding: utf-8 -*-
"""球「危险话术 → 唤起监控台 → 自动开始检测」的离线单测（含 media 退让）。

不连服务、不点窗口：把 `_http_json` / `open_console` 换掉，只看决策与调用参数。
跑法：python 程序\\tools\\test_ball_autoreact.py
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


SHELL = {"hwnd": 133720, "title": "DualGuard 声影鉴真 · 监控台", "exe": "electron.exe",
         "width": 1586, "height": 992, "kind": "other", "meeting": False}
BALL = {"hwnd": 265570, "title": "DGBall", "exe": "python.exe",
        "width": 52, "height": 52, "kind": "other", "meeting": False}
MEET_APP = {"hwnd": 463686, "title": "蒸汽机车的快速会议", "exe": "wemeetapp.exe",
            "width": 1022, "height": 788, "kind": "meeting", "meeting": True}
PLAYER_BIG = {"hwnd": 2168, "title": "AF_p02_to_p01", "exe": "ApplicationFrameHost.exe",
              "width": 916, "height": 1408, "kind": "media", "meeting": False}
PLAYER_SMALL = {"hwnd": 5521, "title": "IMG_0001.JPG", "exe": "ApplicationFrameHost.exe",
                "width": 420, "height": 300, "kind": "other", "meeting": False}

W_BOTH = {"windows": [SHELL, BALL, PLAYER_BIG, MEET_APP]}
W_PLAYER = {"windows": [SHELL, BALL, PLAYER_BIG, PLAYER_SMALL]}
W_NONE = {"windows": [SHELL, BALL, PLAYER_SMALL]}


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
    def __init__(self, target=None, args=(), daemon=None, **_kw):
        self._t, self._a = target, args

    def start(self):
        self._t(*self._a)


def reset(windows: dict, running: bool = False, allow_media: bool = True):
    calls.clear()
    bsh._http_json = fake_http                      # type: ignore[assignment]
    fake_http.windows = windows                     # type: ignore[attr-defined]
    fake_http.state = {"running": running}          # type: ignore[attr-defined]
    bsh.threading.Thread = NoThread                 # type: ignore[assignment]
    bsh.open_console = lambda ball: "监控台已切到前台"    # type: ignore[assignment]
    bsh.BALL_ALLOW_MEDIA = allow_media              # type: ignore[assignment]
    bsh._auto_last["t"] = 0.0
    bsh._auto_last["rx"] = None


def ev(scam: str = "danger", rx: float = 100.0, status: str = "alert") -> dict:
    return {"status": status, "message": "这句话像是冒充客服", "message_level": "danger",
            "received_at": rx,
            "evidence": {"scam_level": scam, "scam_rule": "R2", "scam_text": "把卡号报一下"}}


print("== 1. 会议优先：两个都有时选会议，不挑更大的播放器 ==")
reset(W_BOTH)
win, is_media = bsh._target_window()
check("选会议窗口", bool(win) and win["hwnd"] == 463686, str(win and win.get("title")))
check("is_media=False", is_media is False)

print("== 2. 没有会议窗口时退到播放器 ==")
reset(W_PLAYER)
win, is_media = bsh._target_window()
check("选播放器", bool(win) and win["hwnd"] == 2168, str(win and win.get("title")))
check("is_media=True", is_media is True)
check("小照片不被当播放器", win is not None and win["hwnd"] != 5521)

print("== 3. SHENYING_BALL_ALLOW_MEDIA=0：一个会议都没有就放弃 ==")
reset(W_PLAYER, allow_media=False)
win, is_media = bsh._target_window()
check("返回 None", win is None, str(win))

print("== 4. 自己的壳和球永远不进候选 ==")
reset({"windows": [SHELL, BALL]})
win, is_media = bsh._target_window()
check("None", win is None)

print("== 5. 只认 alert + danger ==")
ball = FakeBall()
reset(W_BOTH)
bsh._auto_react(ball, ev(scam="warn"))
check("warn 不联动", not ball.toasts and not calls)
reset(W_BOTH)
bsh._auto_react(ball, ev(status="listening"))
check("listening 不联动", not ball.toasts and not calls)

print("== 6. 会议场景：唤起 + 启动采集 ==")
ball = FakeBall()
reset(W_BOTH)
bsh._auto_react(ball, ev())
start = [d for u, d in calls if u.endswith("/capture/start")]
check("调了 /capture/start", len(start) == 1, str(start))
check("目标是会议窗口", bool(start) and start[0].get("hwnd") == 463686, str(start))
check("气泡说已开始检测", any("已开始检测" in t for t in ball.toasts), str(ball.toasts))

print("== 7. 播放器场景：气泡必须写清抓的是播放器 ==")
ball = FakeBall()
reset(W_PLAYER)
bsh._auto_react(ball, ev(rx=150.0))
start = [d for u, d in calls if u.endswith("/capture/start")]
check("目标是播放器窗口", bool(start) and start[0].get("hwnd") == 2168, str(start))
check("气泡写明播放器窗口", any("抓的是播放器窗口" in t for t in ball.toasts), str(ball.toasts))

print("== 8. 同一条事件只联动一次 ==")
ball = FakeBall()
reset(W_BOTH)
bsh._auto_react(ball, ev(rx=200.0))
n1 = len(calls)
bsh._auto_react(ball, ev(rx=200.0))
check("第二次同 received_at 不重复", len(calls) == n1, f"{n1} -> {len(calls)}")

print("== 9. 已经在采集就不动（手动框选优先级更高）==")
ball = FakeBall()
reset(W_BOTH, running=True)
bsh._auto_react(ball, ev(rx=300.0))
check("没调 /capture/start", not [u for u, _ in calls if u.endswith("/capture/start")], str(calls))
check("气泡说已在采集", any("已在采集" in t for t in ball.toasts), str(ball.toasts))

print("== 10. 冷却期内换了事件也不联动 ==")
ball = FakeBall()
reset(W_BOTH)
bsh._auto_react(ball, ev(rx=400.0))
n = len(calls)
bsh._auto_react(ball, ev(rx=401.0))
check("冷却期内跳过", len(calls) == n, f"{n} -> {len(calls)}")

print()
print(f"结论：{'PASS' if not fails else 'FAIL'}（{len(fails)} 条失败）")
if fails:
    print("失败用例：" + "、".join(fails))
sys.exit(0 if not fails else 1)
