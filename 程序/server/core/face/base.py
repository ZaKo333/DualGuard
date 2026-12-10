"""人脸通道适配层 —— 定义"外部人脸模块"与主系统的唯一契约。

背景：人脸检测 + 真伪判定由另一位同学负责，本系统不实现。但不能把主链路
赌在对方的交付上，所以这里做三件事：

1. 契约（本文件）：对方只要满足 FaceAnalyzer 约定，就能被无缝接入。
2. 校验（normalize_result）：结果字段/类型/范围不对，立刻判为"未接入"并降级，
   而不是把 NaN 塞进融合层污染告警。
3. 兜底（registry 的降级链）：plugin → remote → baseline → off，
   任何一环挂了自动往下走，UI 上明确显示当前用的是哪一档。

对方可选的两种交付形态：
  A) Python 模块：`analyze(frame_bgr: np.ndarray, meta: dict) -> dict`
     或类 `FaceAnalyzer` 带 `.analyze()` 方法、`.warmup()`、`.close()`
  B) 独立 HTTP 服务：`POST /analyze`，multipart 字段 `file`=JPEG，返回同结构 JSON
"""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from typing import Any

import numpy as np

# 契约字段
REQUIRED_KEYS = ("p_fake",)


class ContractError(ValueError):
    """对方返回的结果不满足契约。"""


@dataclass
class FaceResult:
    p_fake: float | None = None  # 0=真 1=伪造；None 表示该帧没判定（如未检出人脸）
    conf: float = 0.0  # 该判定的置信度/质量分 0~1
    bbox: tuple[int, int, int, int] | None = None  # x,y,w,h 像素（已映射回上传帧坐标）
    backend: str = ""
    latency_ms: float = 0.0
    note: str = ""  # 面向用户的一句说明，如"未检出人脸"
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        if self.p_fake is not None:
            d["p_fake"] = round(float(self.p_fake), 4)
        d["conf"] = round(float(self.conf), 4)
        d["latency_ms"] = round(float(self.latency_ms), 1)
        if self.bbox is not None:
            d["bbox"] = [int(v) for v in self.bbox]
        return d


def normalize_result(obj: Any, backend: str = "", latency_ms: float = 0.0) -> FaceResult:
    """把对方返回的 dict 收敛成 FaceResult；不合契约就抛 ContractError。

    宽容但严格：字段缺失/多出不报错（对方可能加自己的调试字段），
    但 p_fake 必须存在，且必须是 None 或 [0,1] 内的数字。
    """
    if obj is None:
        return FaceResult(p_fake=None, backend=backend, latency_ms=latency_ms, note="未返回结果")
    if isinstance(obj, FaceResult):
        obj.backend = obj.backend or backend
        obj.latency_ms = obj.latency_ms or latency_ms
        return obj
    if not isinstance(obj, dict):
        raise ContractError(f"期望 dict，收到 {type(obj).__name__}")

    if "p_fake" not in obj:
        # 兼容常见命名差异，减少对接摩擦
        for alt in ("prob", "score", "fake_prob", "p", "confidence"):
            if alt in obj:
                obj = {**obj, "p_fake": obj[alt]}
                break
        else:
            raise ContractError(f"缺少必需字段 p_fake（现有：{sorted(obj)[:8]}）")

    p = obj["p_fake"]
    if p is not None:
        try:
            p = float(p)
        except (TypeError, ValueError) as e:
            raise ContractError(f"p_fake 不是数字：{p!r}") from e
        if not (0.0 <= p <= 1.0):
            raise ContractError(f"p_fake 越界 [0,1]：{p}")
        if np.isnan(p):
            raise ContractError("p_fake 是 NaN")

    conf = obj.get("conf", obj.get("confidence", 0.0))
    try:
        conf = float(conf) if conf is not None else 0.0
    except (TypeError, ValueError):
        conf = 0.0
    conf = min(1.0, max(0.0, conf))

    bbox = obj.get("bbox")
    if bbox is not None:
        try:
            if len(bbox) != 4:
                raise ValueError
            bbox = tuple(int(round(float(v))) for v in bbox)
        except (TypeError, ValueError):
            bbox = None

    return FaceResult(
        p_fake=p,
        conf=conf,
        bbox=bbox,
        backend=backend,
        latency_ms=latency_ms,
        note=str(obj.get("note", "") or ""),
        extra={k: v for k, v in obj.items() if k not in ("p_fake", "conf", "bbox", "note")},
    )


class FaceAnalyzer(ABC):
    """所有后端实现的基类。analyze 必须线程安全（服务端用线程池调用）。"""

    name: str = "base"
    available: bool = False
    reason: str = ""  # 不可用时的原因，直接显示到 /api/model-info

    def warmup(self) -> None:  # noqa: B027  可选钩子
        pass

    @abstractmethod
    def analyze(self, frame_bgr: np.ndarray, meta: dict) -> FaceResult | None:
        ...

    def close(self) -> None:  # noqa: B027
        pass

    def timed(self, fn) -> tuple[Any, float]:
        t0 = time.perf_counter()
        out = fn()
        return out, (time.perf_counter() - t0) * 1000.0


class NullFaceAnalyzer(FaceAnalyzer):
    """不判决。UI 应显示"人脸通道未接入"，而不是显示 0 分（0 分会被误读成"真人"）。"""

    name = "off"

    def __init__(self, reason: str = "人脸通道未接入（预留接口）"):
        self.available = False
        self.reason = reason

    def analyze(self, frame_bgr: np.ndarray, meta: dict) -> FaceResult | None:
        return None
