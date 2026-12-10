"""声影鉴真 v2 · 客户端 ↔ 服务端实时协议（v0.2）

单条 WebSocket：上行二进制帧（本模块定义），下行 JSON 文本帧。

上行帧布局（固定 20 字节头 + meta_json + payload）：

    offset  size  field
    0       4     magic  b"SV02"
    4       1     mtype  (见 MsgType)
    5       1     flags  保留，置 0
    6       4     seq    uint32 LE，单调递增
    10      8     t_ms   uint64 LE，采集时刻（客户端 monotonic 毫秒）
    18      2     meta_len uint16 LE
    20      N     meta   UTF-8 JSON（紧凑，无空格）
    20+N    M     payload

设计取舍：
- 头定长、字段定宽，客户端用 struct 一次打包，避免逐字段编解码开销。
- meta 用 JSON 而不上 protobuf：字段会频繁微调，可读性 > 省字节；
  真正的体量在 payload（JPEG / PCM），meta 只有几百字节。
- 不做分片与重传：实时场景丢一帧远好于等重传。
"""

from __future__ import annotations

import json
import struct
from dataclasses import dataclass, field
from typing import Any

MAGIC = b"SV02"
HEADER = struct.Struct("<4sBBIQH")
assert HEADER.size == 20, HEADER.size
HEADER_SIZE = HEADER.size  # 20


class MsgType:
    AUDIO_PCM16 = 1  # payload: int16 LE, 16kHz mono
    FACE_ROI_JPEG = 2  # payload: JPEG bytes（已对齐的人脸或用户框选区域）
    HEARTBEAT = 3  # payload 空
    CONFIG = 4  # payload 空，meta 携带会话配置
    CLOSE = 5
    # 活体一次性核验：meta 带 op=start|segment|cancel，payload 为 {"frames":[b64,...]}
    LIVENESS = 6


@dataclass
class Frame:
    mtype: int
    seq: int
    t_ms: int
    meta: dict[str, Any] = field(default_factory=dict)
    payload: bytes = b""

    def to_bytes(self) -> bytes:
        meta = json.dumps(self.meta, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(meta) > 0xFFFF:
            raise ValueError(f"meta too large: {len(meta)}")
        head = HEADER.pack(MAGIC, self.mtype, 0, self.seq, self.t_ms, len(meta))
        return head + meta + self.payload

    @classmethod
    def from_bytes(cls, buf: bytes | bytearray | memoryview) -> "Frame":
        mv = memoryview(buf)
        if len(mv) < HEADER_SIZE:
            raise ValueError(f"frame too short: {len(mv)}")
        magic, mtype, _flags, seq, t_ms, meta_len = HEADER.unpack_from(mv, 0)
        if magic != MAGIC:
            raise ValueError(f"bad magic: {magic!r}")
        end = HEADER_SIZE + meta_len
        if len(mv) < end:
            raise ValueError("truncated meta")
        meta = json.loads(bytes(mv[HEADER_SIZE:end]).decode("utf-8")) if meta_len else {}
        return cls(mtype=mtype, seq=seq, t_ms=t_ms, meta=meta, payload=bytes(mv[end:]))


# ---------------------------------------------------------------- 下行 JSON


def score_message(
    *,
    seq: int,
    t_ms: int,
    face: dict | None = None,
    audio: dict | None = None,
    fused: dict | None = None,
    recheck: dict | None = None,
    latency_ms: float | None = None,
    model: str | None = None,
    error: str | None = None,
) -> str:
    """构造下行分数帧。字段缺失一律为 None（客户端必须能容忍，不能崩溃）。"""
    obj: dict[str, Any] = {"seq": seq, "t": t_ms}
    if face is not None:
        obj["face"] = face
    if audio is not None:
        obj["audio"] = audio
    if fused is not None:
        obj["fused"] = fused
    if recheck is not None:
        obj["recheck"] = recheck
    if latency_ms is not None:
        obj["latency_ms"] = round(latency_ms, 1)
    if model:
        obj["model"] = model
    if error:
        obj["error"] = error
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


# ---------------------------------------------------------------- 常量

AUDIO_SR = 16000
AUDIO_CHUNK_MS = 250
AUDIO_CHUNK_SAMPLES = AUDIO_SR * AUDIO_CHUNK_MS // 1000  # 4000
PROTOCOL_VERSION = "0.2"
