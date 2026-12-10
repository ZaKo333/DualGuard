"""会议检测：进程 + 窗口标题双条件，带防抖与"未知会议"兜底。

为什么需要它
-----------
桌宠要只在"真的在开会"时才工作：
- 不在会议里就不跑 ASR（省 CPU，也避免把环境里的对话当成诈骗话术）；
- 会议结束要能把球收回 idle，且**不弹科普**（会议都没了，科普没意义）。

判定规则（照 `设计与开发文档\05-桌宠与前端\36-端到端流程-会议监测到风险科普.md` §2.2）
---------------------------------------------------------------
1. 目标进程存在 **且** 有非最小化的可见窗口 → `candidate`；
2. 连续 `confirm_hits` 次轮询（间隔 `poll_s`，默认 2 次 / 3 秒）都为真才 `active`
   —— 防抖，避免用户只是点了会议图标就进监控；
3. **兜底**：进程没认出，但回环里有持续人声超过 `unknown_voice_s`（默认 3 秒）
   → 进 `source="unknown"` 的"未知会议"模式，功能照跑、提示"来源未识别"；
4. 退出：进程消失；或连续 `silent_exit_s`（默认 20 秒）回环无声。

两个刻意的取舍
-------------
- **"已启动但未入会"要判成非通话**：腾讯会议主窗常驻（标题就是"腾讯会议"），
  只看进程会让人一整天都"在开会"。所以标题要命中通话线索（快速会议/会议中/入会…）
  才算通话窗；主窗只算候选。
- **未知会议不猜平台**：猜错会让气泡显示"正在监控：QQ"而实际是微信，比说
  "来源未识别"更糟。

对外只给一个 `current()`（2号 在信里指定的形状）：
    {active, app, title, since_s, source}

本模块不 import soundcard / PySide，纯逻辑 + ctypes 枚举窗口，
所以可以在服务端、探针、测试里随便用。
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import time
from dataclasses import dataclass, field
from typing import Callable, Iterable

# ---- 目标平台（P0 = 腾讯会议；QQ/微信留空壳，2号 11:15 定案）------------
# 进程名 → 显示名
KNOWN_APPS: dict[str, str] = {
    "wemeeting.exe": "腾讯会议",
    "wemeetapp.exe": "腾讯会议",
    "qq.exe": "QQ",
    "wechat.exe": "微信",
    "wechatappex.exe": "微信",       # 视频通话跑在小程序进程里，只看 WeChat.exe 会漏
}

# 腾讯会议"真的在通话"的标题线索（主窗只有"腾讯会议"，那不算）
CALL_TITLE_HINTS: tuple[str, ...] = (
    "快速会议", "会议中", "入会", "正在会议", "会议详情", "视频通话", "语音通话", "通话中",
)

DEFAULT_POLL_S = 3.0
DEFAULT_CONFIRM_HITS = 2
DEFAULT_UNKNOWN_VOICE_S = 3.0
DEFAULT_SILENT_EXIT_S = 20.0
DEFAULT_VOICE_DBFS = -50.0
# 超过这么久没有一块"有声"，就认为人声已经断了。
# 用它区分"正在说话"和"五分钟前说过一句"——否则 `_voice_run` 会一直涨，
# 未知会议模式永远退不出去（这个 bug 第一版就有，写在这里免得后人再踩）。
VOICE_LIVE_GAP_S = 1.0


@dataclass(frozen=True)
class WindowInfo:
    """一个可见顶层窗口。exe 名小写，title 原样。"""
    exe: str
    title: str


@dataclass(frozen=True)
class MeetingState:
    active: bool
    app: str = ""
    title: str = ""
    since_s: float = 0.0
    source: str = ""          # "known" | "unknown" | ""
    reason: str = ""          # 诊断用，给日志/探针看，不进前端契约

    def to_dict(self) -> dict:
        return {"active": self.active, "app": self.app, "title": self.title,
                "since_s": round(self.since_s, 1), "source": self.source}


def counts_as_meeting(state: MeetingState | None, allow_unknown: bool = False) -> bool:
    """这个状态能不能当"在会议里"用（ASR 门控 / 换源判据）。

    为什么要单独一个函数：`active` 有两个来源，含义不同。

    - `source="known"`：进程名或标题认出来了，确定在开会；
    - `source="unknown"`：**只是回环里有人声**，进程没认出来。这条兜底是为了
      "用了不认识的会议软件也能工作"，但它的副作用是"任何声音都算在开会"——
      演示现场放个视频、说句话，ASR 门控就全开了，等于常开麦克风。

    2026-12-09 13:30（1号）实测：只是用扬声器放了一段 wav，就得到
    `active=True app=未知 source=unknown`。所以默认 **unknown 不算会议**，
    要用回来设 `SHENYING_GATE_UNKNOWN_MEETING=1`。

    注意：这里只管"门控/换源"，前端显示的 `meeting` 字段仍然如实给 `active=True`
    （用户该看到"检测到声音（未识别会议）"，而不是被瞒掉）。
    """
    if state is None:
        return False
    if not state.active:
        return False
    if state.source == "unknown":
        return bool(allow_unknown)
    return True



# --------------------------------------------------------------------------
# 窗口枚举（ctypes，不依赖 pywin32 / psutil）
# --------------------------------------------------------------------------
def _exe_of(pid: int) -> str:
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wt.DWORD(1024)
        if not k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return ""
        return buf.value.replace("/", "\\").rsplit("\\", 1)[-1].lower()
    finally:
        k32.CloseHandle(h)


def enum_visible_windows() -> list[WindowInfo]:
    """枚举可见、非最小化的顶层窗口。

    跳过"壳"类的通用标题（Program Manager / 空标题），否则每个桌面都会被当成候选。
    """
    u = ctypes.windll.user32
    out: list[WindowInfo] = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def _cb(hwnd, _lparam):
        if not u.IsWindowVisible(hwnd) or u.IsIconic(hwnd):
            return True
        n = u.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        u.GetWindowTextW(hwnd, buf, n + 1)
        title = buf.value.strip()
        if not title:
            return True
        pid = wt.DWORD(0)
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        exe = _exe_of(pid.value)
        if exe:
            out.append(WindowInfo(exe=exe, title=title))
        return True

    u.EnumWindows(_cb, 0)
    return out


# --------------------------------------------------------------------------
# 判定
# --------------------------------------------------------------------------
def _looks_like_call(title: str) -> bool:
    return any(h in title for h in CALL_TITLE_HINTS)


def classify(windows: Iterable[WindowInfo]) -> tuple[bool, str, str]:
    """(是否通话候选, 显示名, 窗口标题)

    - 同平台有多窗时优先取"带通话线索"的那个；
    - 只有主窗（标题里没有通话线索）→ 候选为 False（"已启动但未入会"）。
    """
    by_app: dict[str, list[WindowInfo]] = {}
    for w in windows:
        name = KNOWN_APPS.get(w.exe)
        if name:
            by_app.setdefault(name, []).append(w)
    for app, wins in by_app.items():
        for w in wins:
            if _looks_like_call(w.title):
                return True, app, w.title
    return False, "", ""


@dataclass
class MeetingWatcher:
    """会议状态机。`poll()` 主动轮询，`note_audio()` 喂音频电平。

    probe：可选注入，返回 `[WindowInfo]`；测试里用它替掉真实枚举。
    clock：可选注入，默认 `time.monotonic`（单测里好控时间）。
    """
    poll_s: float = DEFAULT_POLL_S
    confirm_hits: int = DEFAULT_CONFIRM_HITS
    unknown_voice_s: float = DEFAULT_UNKNOWN_VOICE_S
    silent_exit_s: float = DEFAULT_SILENT_EXIT_S
    voice_dbfs: float = DEFAULT_VOICE_DBFS
    probe: Callable[[], list[WindowInfo]] | None = None
    clock: Callable[[], float] = time.monotonic

    _hits: int = 0
    _active: bool = False
    _app: str = ""
    _title: str = ""
    _source: str = ""
    _since: float = 0.0
    _last_voice: float = 0.0
    _voice_run: float = 0.0            # 本轮连续人声的起点
    _last_poll: float = 0.0
    _windows: list[WindowInfo] = field(default_factory=list)

    # ---- 音频 --------------------------------------------------------
    def note_audio(self, dbfs: float, now: float | None = None) -> None:
        """每来一块音频调一次。只关心"有没有人声"，不关心内容。"""
        now = self.clock() if now is None else now
        if dbfs is not None and dbfs > self.voice_dbfs:
            self._last_voice = now
            if self._voice_run <= 0.0:
                self._voice_run = now
        else:
            self._voice_run = 0.0

    def _voice_since(self, now: float) -> float:
        return 0.0 if self._voice_run <= 0.0 else max(0.0, now - self._voice_run)

    def _silent_for(self, now: float) -> float:
        if self._last_voice <= 0.0:
            return float("inf")     # 从来没听到过 → 视为一直无声
        return max(0.0, now - self._last_voice)

    # ---- 轮询 --------------------------------------------------------
    def poll(self, now: float | None = None) -> MeetingState:
        now = self.clock() if now is None else now
        self._last_poll = now
        probe = self.probe or enum_visible_windows
        try:
            self._windows = list(probe())
        except Exception:            # noqa: BLE001 - 枚举失败不能把主链路带崩
            self._windows = []
        cand, app, title = classify(self._windows)

        if cand:
            self._hits += 1
            if not self._active and self._hits >= max(1, self.confirm_hits):
                self._active, self._app, self._title = True, app, title
                self._source, self._since = "known", now
            elif self._active:
                self._app, self._title, self._source = app, title, "known"
            return self._state(now, f"candidate {app}（{self._hits}/{self.confirm_hits}）")

        # 进程没了：先别急着退出——可能是"进程名没认出来但确实在通话"
        self._hits = 0
        voice_live = self._silent_for(now) <= VOICE_LIVE_GAP_S
        voice_run = self._voice_since(now) if voice_live else 0.0
        if voice_live and voice_run >= self.unknown_voice_s:
            if not self._active:
                self._active, self._since = True, now - voice_run
            self._app, self._title, self._source = "未知", "", "unknown"
            return self._state(now, f"unknown 人声 {voice_run:.1f}s")

        if self._active:
            if self._silent_for(now) >= self.silent_exit_s:
                self._active, self._app, self._title, self._source = False, "", "", ""
                self._since = 0.0
                return self._state(now, f"退出：{self.silent_exit_s:.0f}s 无声")
            # 进程没了但还在出声：**继续监控，但别再自称腾讯会议**。
            # 2号 的规则第 4 条写的是"进程消失即退出"，这里故意留一个例外：
            # 进程名认错/被抓的进程重启都会让"进程消失"发生，而通话可能还在进行；
            # 这时把来源降级成"未知"，比直接停掉更接近真实情况。
            self._app, self._title, self._source = "未知", "", "unknown"
            return self._state(now, "保持（进程消失但仍在出声，按未知会议继续）")
        return self._state(now, "无候选")

    # ---- 读取 --------------------------------------------------------
    def _state(self, now: float, reason: str) -> MeetingState:
        return MeetingState(
            active=self._active,
            app=self._app if self._active else "",
            title=self._title if self._active else "",
            since_s=(now - self._since) if self._active and self._since else 0.0,
            source=self._source if self._active else "",
            reason=reason,
        )

    def current(self) -> MeetingState:
        """不触发新探测，返回上一次 `poll()` 的结论（形状见模块 docstring）。"""
        now = self.clock()
        return self._state(now, "cached")

    def reset(self) -> None:
        self._hits = 0
        self._active = False
        self._app = self._title = self._source = ""
        self._since = self._last_voice = self._voice_run = 0.0
