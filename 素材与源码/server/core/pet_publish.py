# -*- coding: utf-8 -*-
"""把桌宠事件推给服务端（`POST /api/pet/event`），给前端订阅用。

为什么单独一层、而不是在 `_on_event` 里直接 `urllib`：那条路在 Qt 主线程上，
一次 200ms 的 HTTP 超时就会让电平条卡住。

这里做的事：
    后台一个守护线程 + 容量 1 的队列（只留最新一条）
    → 主线程 `publish(event)` 只做 `put_nowait`，永不阻塞
    → 线程里 `POST`，失败静默（服务端没起也不影响桌宠本身）

`publish()` 返回 False 表示"这条被更新的一条顶掉了"——桌宠快速连出几条时，
前端只看到最新的，本来也该如此（状态机不需要中间态）。
"""

from __future__ import annotations

import json
import queue
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parents[2]   # 素材与源码\（parents[1] 是 server\）
_DEFAULT_BASE = "http://127.0.0.1:8000"

# 告警类事件的重试策略：服务端正在重启（演练期 2号 会掐 8000）时，
# 「红球」这一条如果丢了，观众就什么都看不到。普通状态事件不重试，宁可只留最新一条。
# 12-09 19:35（2号 提）：原先 3 次 × (0.2+0.6) 只有 0.8 秒窗口，而 8000 冷启动实测
# 2.6~4.9 秒——防的正是"重启那两秒"，窗口却比它还短。改成 4 次、累计 5.3 秒。
_TRIES_IMPORTANT = 4
_BACKOFF = (0.2, 0.6, 1.5, 3.0)


def _is_important(ev: dict) -> bool:
    """告警/危险事件：status 是 alert，或 message_level 是 warn/danger。

    2026-12-09 之前这里是"一律不重试"——8000 重启那两秒正好落在告警上就会静默丢失。
    """
    st = str(ev.get("status") or "").lower()
    lv = str(ev.get("message_level") or ev.get("level") or "").lower()
    return st in ("alert", "danger") or lv in ("warn", "danger", "high")



def _token() -> str:
    """令牌优先环境变量，其次 secrets.bat（与 svc_host 注入的同一份）。"""
    import os

    env = os.getenv("SHENYING_TOKEN", "").strip()
    if env:
        return env
    p = HERE / "secrets.bat"
    if not p.exists():
        return ""
    txt = p.read_text(encoding="gbk", errors="ignore")
    m = re.search(r'set\s+"?SHENYING_TOKEN=([^\s"]+)', txt)
    return m.group(1) if m else ""


class PetPublisher:
    def __init__(self, base: str | None = None, timeout: float = 2.0) -> None:
        self.base = (base or _DEFAULT_BASE).rstrip("/")
        self.timeout = timeout
        self._q: queue.Queue = queue.Queue(maxsize=1)
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._loop, name="pet-publish", daemon=True)
        self.sent = 0
        self.dropped = 0
        self.failed = 0
        self.last_error = ""
        self.last_ok_at = 0.0

    # ---- 外部接口 ---------------------------------------------------
    def start(self) -> "PetPublisher":
        self._t.start()
        return self

    def publish(self, event: Any) -> bool:
        """非阻塞。返回 False 表示顶掉了旧的一条（或放不进去）。"""
        try:
            d = event.to_dict() if hasattr(event, "to_dict") else dict(event)
        except Exception:  # noqa: BLE001
            return False
        try:
            self._q.put_nowait(d)
            return True
        except queue.Full:
            pass
        # 队列里已经有一条还没发出去：丢掉旧的、换成新的（状态机只关心最新）
        try:
            self._q.get_nowait()
            self.dropped += 1
        except queue.Empty:
            pass
        try:
            self._q.put_nowait(d)
        except queue.Full:
            return False
        return False

    def close(self) -> None:
        self._stop.set()
        try:
            self._q.put_nowait(None)
        except queue.Full:
            pass

    def stats(self) -> dict:
        return {"sent": self.sent, "dropped": self.dropped, "failed": self.failed,
                "last_error": self.last_error, "last_ok_at": self.last_ok_at}

    # ---- 线程 -------------------------------------------------------
    def _loop(self) -> None:
        tok = _token()
        url = self.base + "/api/pet/event"
        while not self._stop.is_set():
            try:
                item = self._q.get(timeout=0.5)
            except queue.Empty:
                continue
            if item is None:
                break
            body = json.dumps(item, ensure_ascii=False).encode("utf-8")
            # 告警类事件要尽力送到：丢了它，球不会变红、监控台也不记这一场
            tries = _TRIES_IMPORTANT if _is_important(item) else 1
            for k in range(tries):
                req = urllib.request.Request(
                    url, data=body, method="POST",
                    headers={"Content-Type": "application/json",
                             **({"X-API-Key": tok} if tok else {})})
                try:
                    with urllib.request.urlopen(req, timeout=self.timeout) as r:
                        r.read()
                    self.sent += 1
                    self.last_ok_at = time.time()
                    break
                except urllib.error.HTTPError as e:
                    self.failed += 1
                    self.last_error = f"HTTP {e.code}"
                    if e.code in (401, 403):
                        # 令牌错/服务端换过令牌：重读一次 secrets.bat 再试
                        tok = _token()
                        continue
                    if e.code >= 500 and k + 1 < tries:
                        # 用 stop.wait 而不是 sleep：close() 时要能立刻醒过来退出，
                        # 否则后台线程会一直拖到退避结束（test_pet_hub 就抓到过这个）
                        if self._stop.wait(_BACKOFF[min(k, len(_BACKOFF) - 1)]):
                            break
                        continue
                    break
                except Exception as e:  # noqa: BLE001 - 服务端没起是正常情况
                    self.failed += 1
                    self.last_error = f"{type(e).__name__}"
                    if k + 1 < tries:
                        if self._stop.wait(_BACKOFF[min(k, len(_BACKOFF) - 1)]):
                            break
                        continue
                    break
