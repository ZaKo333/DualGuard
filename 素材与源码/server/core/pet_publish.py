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
            req = urllib.request.Request(
                url, data=body, method="POST",
                headers={"Content-Type": "application/json",
                         **({"X-API-Key": tok} if tok else {})})
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    r.read()
                self.sent += 1
                self.last_ok_at = time.time()
            except urllib.error.HTTPError as e:
                self.failed += 1
                self.last_error = f"HTTP {e.code}"
            except Exception as e:  # noqa: BLE001 - 服务端没起是正常情况
                self.failed += 1
                self.last_error = f"{type(e).__name__}"
