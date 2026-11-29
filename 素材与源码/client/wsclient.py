"""客户端 ↔ 服务端的 WebSocket 链路。

职责：
  - 连接、握手（hello）、下发 CONFIG（fps / 音频参数 / ROI）；
  - 把队列里的 JPEG 帧与 PCM 分片打上 seq/时间戳发出去；
  - 收下行分数交给 UI 回调；
  - 断线自动重连（指数退避），断线期间**丢弃采集数据**而不是攒着——
    攒下来的数据重连后会瞬间涌出，直接毁掉实时性。

不做的事：解码、渲染、弹窗。那些属于 UI 层，这里只管"把数据送到、把结论拿回来"。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Callable

from shared.protocol import AUDIO_CHUNK_MS, AUDIO_SR, Frame, MsgType

log = logging.getLogger("client.link")


@dataclass
class LinkStats:
    connected: bool = False
    sid: str = ""
    face_backend: str = ""
    face_available: bool = False
    demo: bool = False
    face_sent: int = 0
    audio_sent: int = 0
    replies: int = 0
    bytes_out: int = 0
    reconnects: int = 0
    rtt_ms: float = 0.0
    last_error: str = ""
    sent_at: dict[int, float] = field(default_factory=dict)


class ServerLink:
    def __init__(
        self,
        url: str,
        token: str = "",
        *,
        fps: float = 4.0,
        roi: tuple[int, int, int, int] | None = None,
        max_width: int = 960,
        on_hello: Callable[[dict], None] | None = None,
        on_score: Callable[[dict], None] | None = None,
        on_status: Callable[[LinkStats], None] | None = None,
        on_liveness: Callable[[dict], None] | None = None,
    ) -> None:
        self.url = url
        self.token = token
        self.fps = fps
        self.roi = roi
        self.max_width = max_width
        self.stats = LinkStats()
        self._on_hello = on_hello
        self._on_score = on_score
        self._on_status = on_status
        self._on_liveness = on_liveness
        self._seq = 0
        # 活体核验是"按需触发"的控制消息：不占视频/音频队列，单独一条通道
        self._ctrl_q: asyncio.Queue | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    def post_liveness(self, meta: dict, frames: list[str] | None = None) -> bool:
        """线程安全地投一条活体控制消息（UI 线程调用）。返回是否投递成功。"""
        q = self._ctrl_q
        loop = self._loop
        if q is None or loop is None or loop.is_closed():
            return False
        payload = json.dumps({"frames": frames or []}).encode("utf-8")
        try:
            loop.call_soon_threadsafe(q.put_nowait, (dict(meta), payload))
            return True
        except Exception:  # noqa: BLE001
            return False

    # ------------------------------------------------------------------ 主循环

    async def run(self, video_q: asyncio.Queue, audio_q: asyncio.Queue, stop: asyncio.Event) -> None:
        backoff = 1.0
        while not stop.is_set():
            try:
                await self._session(video_q, audio_q, stop)
                backoff = 1.0
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                self.stats.connected = False
                self.stats.last_error = f"{type(e).__name__}: {e}"
                log.warning("连接失败（第 %d 次重试）：%s: %s", self.stats.reconnects + 1,
                            type(e).__name__, e)
                self._notify()
                if stop.is_set():
                    break
                self.stats.reconnects += 1
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 15.0)

    async def _session(self, video_q: asyncio.Queue, audio_q: asyncio.Queue, stop: asyncio.Event) -> None:
        import websockets

        url = self.url
        if self.token:
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}token={self.token}"

        async with websockets.connect(url, max_size=8 * 1024 * 1024, ping_interval=20) as ws:
            self._loop = asyncio.get_running_loop()
            self._ctrl_q = asyncio.Queue()
            hello = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
            self.stats.connected = True
            self.stats.sid = str(hello.get("sid", ""))
            self.stats.face_backend = str(hello.get("face_backend", ""))
            self.stats.face_available = bool(hello.get("face_available", False))
            self.stats.demo = bool(hello.get("demo", False))
            self.stats.last_error = ""
            if self._on_hello:
                self._on_hello(hello)
            self._notify()

            await ws.send(
                Frame(
                    mtype=MsgType.CONFIG,
                    seq=0,
                    t_ms=int(time.time() * 1000),
                    meta={
                        "fps": self.fps,
                        "audio_sr": AUDIO_SR,
                        "audio_chunk_ms": AUDIO_CHUNK_MS,
                        "roi": list(self.roi) if self.roi else None,
                        "max_width": self.max_width,
                    },
                    payload=b"",
                ).to_bytes()
            )

            tasks = [
                asyncio.create_task(self._video_sender(ws, video_q, stop)),
                asyncio.create_task(self._audio_sender(ws, audio_q, stop)),
                asyncio.create_task(self._receiver(ws, stop)),
                asyncio.create_task(self._heartbeat(ws, stop)),
                asyncio.create_task(self._ctrl_sender(ws, stop)),
            ]
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for t in done:
                exc = t.exception()
                if exc is not None:
                    raise exc

    # ------------------------------------------------------------------ 发送

    def _next_seq(self) -> int:
        self._seq = (self._seq + 1) & 0xFFFFFFFF
        return self._seq

    async def _video_sender(self, ws, q: asyncio.Queue, stop: asyncio.Event) -> None:
        await self._sender(ws, q, stop, MsgType.FACE_ROI_JPEG, {"q": 0}, count_face=True)

    async def _audio_sender(self, ws, q: asyncio.Queue, stop: asyncio.Event) -> None:
        await self._sender(
            ws, q, stop, MsgType.AUDIO_PCM16, {"sr": AUDIO_SR, "ms": AUDIO_CHUNK_MS}, count_face=False
        )

    async def _sender(self, ws, q: asyncio.Queue, stop: asyncio.Event, mtype: int, meta: dict,
                      *, count_face: bool) -> None:
        from websockets.exceptions import ConnectionClosed

        while not stop.is_set():
            payload = await q.get()
            frame_meta = meta
            if isinstance(payload, tuple):
                # 视频帧带帧级元信息（人脸像素尺寸等）；音频仍是纯 bytes
                payload, extra = payload
                if isinstance(extra, dict):
                    frame_meta = {**meta, **extra}
            seq = self._next_seq()
            data = Frame(
                mtype=mtype, seq=seq, t_ms=int(time.time() * 1000), meta=frame_meta, payload=payload
            ).to_bytes()
            try:
                await ws.send(data)
            except ConnectionClosed:
                return  # 断线交给外层重连，这里静默退出，别把异常抛成 1011
            self.stats.bytes_out += len(data)
            if count_face:
                self.stats.face_sent += 1
            else:
                self.stats.audio_sent += 1
            self.stats.sent_at[seq] = time.perf_counter()
            if len(self.stats.sent_at) > 400:
                for k in sorted(self.stats.sent_at)[:200]:
                    self.stats.sent_at.pop(k, None)

    async def _ctrl_sender(self, ws, stop: asyncio.Event) -> None:
        """活体控制消息通道：只在用户主动核验时才有流量。"""
        from websockets.exceptions import ConnectionClosed

        q = self._ctrl_q
        if q is None:
            return
        while not stop.is_set():
            meta, payload = await q.get()
            data = Frame(
                mtype=MsgType.LIVENESS, seq=self._next_seq(),
                t_ms=int(time.time() * 1000), meta=meta, payload=payload,
            ).to_bytes()
            try:
                await ws.send(data)
                log.info("活体控制消息已发出 op=%s bytes=%d", meta.get("op"), len(data))
            except ConnectionClosed:
                return
            except Exception:  # noqa: BLE001
                # 这条通道挂掉不能静默：界面会一直停在"等结论"上
                log.exception("活体控制消息发送失败")

    async def _heartbeat(self, ws, stop: asyncio.Event) -> None:
        from websockets.exceptions import ConnectionClosed

        while not stop.is_set():
            await asyncio.sleep(5.0)
            try:
                await ws.send(
                    Frame(mtype=MsgType.HEARTBEAT, seq=self._next_seq(), t_ms=int(time.time() * 1000),
                          meta={}, payload=b"").to_bytes()
                )
            except ConnectionClosed:
                return

    # ------------------------------------------------------------------ 接收

    async def _receiver(self, ws, stop: asyncio.Event) -> None:
        from websockets.exceptions import ConnectionClosed

        while not stop.is_set():
            try:
                txt = await ws.recv()
            except ConnectionClosed:
                return
            if isinstance(txt, bytes):
                continue
            try:
                obj = json.loads(txt)
            except json.JSONDecodeError:
                continue
            self.stats.replies += 1
            seq = obj.get("seq")
            t0 = self.stats.sent_at.pop(seq, None) if isinstance(seq, int) else None
            if t0 is not None:
                self.stats.rtt_ms = round((time.perf_counter() - t0) * 1000, 1)
            if obj.get("type") == "liveness":
                log.info("收到活体回包 status=%s next=%s retry=%s reason=%s",
                         obj.get("status"), obj.get("next_idx", obj.get("next_index")),
                         obj.get("retry"), (obj.get("reason") or obj.get("error") or "")[:60])
                if self._on_liveness:
                    self._on_liveness(obj)
                continue
            if self._on_score:
                self._on_score(obj)
            if self.stats.replies % 8 == 0:
                self._notify()

    # ------------------------------------------------------------------ 状态

    def _notify(self) -> None:
        if self._on_status:
            self._on_status(self.stats)
