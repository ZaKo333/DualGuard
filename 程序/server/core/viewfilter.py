"""`/ws/view` 的去重过滤器。

**为什么需要**：面板订阅的是"每秒 12 次的上行帧回包"，但真正会变的只有
几件事——融合等级、两路分数、复核轮次、质量标记。原样转发的结果是面板每秒
收到十几条**内容完全相同**的消息（`seq`/`t`/`latency_ms` 在变，别的都一样），
前端每收到一条就重渲染一次，既费 CPU 又让"分数没变"和"分数在抖"看起来一样。

**判据**：只比"面板真的会用到的字段"，数字四舍五入到 2 位（面板也就显示两位）。
`seq` / `t` / `latency_ms` / `model` 这类每帧都变的字段**不进签名**。

另外两条兜底：
- `MIN_INTERVAL_S`：即使内容一直在变，同一会话最多 5 条/秒（120ms 一条）。
  真机 12fps 时这能把面板消息量压到 1/2~1/3，又不至于让人眼看出卡顿。
- `KEEPALIVE_S`：内容长时间不变也要每 2 秒推一条，否则面板无法区分
  "分数稳定" 和 "连接死了"。

这个模块不依赖 fastapi/websockets，可以单独测（`tools/test_view_dedup.py`）。
"""

from __future__ import annotations

import json
from typing import Any

# 同一会话两条消息的最小间隔（秒）
MIN_INTERVAL_S = 0.2
# 内容没变时的保活间隔（秒）
KEEPALIVE_S = 2.0
# 数字比较精度：面板显示两位小数，签名也只比到两位
_ROUND = 2

# 这些键每帧都变、面板不用，不进签名
_VOLATILE = ("seq", "t", "t_ms", "latency_ms", "model", "sid", "type")


def _round(v: Any) -> Any:
    if isinstance(v, float):
        return round(v, _ROUND)
    if isinstance(v, dict):
        return {k: _round(x) for k, x in v.items() if k not in _VOLATILE}
    if isinstance(v, (list, tuple)):
        return [_round(x) for x in v]
    return v


def signature(obj: dict) -> str:
    """把一条 view 消息压成"面板会看到的内容"的指纹。"""
    return json.dumps(_round(obj), ensure_ascii=False, sort_keys=True, default=str)


class ViewFilter:
    """按会话记录上一条指纹与时间，决定这条要不要推给面板。"""

    def __init__(self, min_interval_s: float = MIN_INTERVAL_S,
                 keepalive_s: float = KEEPALIVE_S) -> None:
        self.min_interval_s = float(min_interval_s)
        self.keepalive_s = float(keepalive_s)
        self._last: dict[str, tuple[str, float]] = {}
        self.sent = 0
        self.suppressed = 0
        self.keepalive = 0

    def should_send(self, sid: str, obj: dict, now: float) -> bool:
        sig = signature(obj)
        prev = self._last.get(sid)
        if prev is None:
            self._last[sid] = (sig, now)
            self.sent += 1
            return True
        prev_sig, prev_t = prev
        gap = now - prev_t

        if sig == prev_sig:
            if gap < self.keepalive_s:
                self.suppressed += 1
                return False
            # 内容没变，但该保活了
            self._last[sid] = (sig, now)
            self.sent += 1
            self.keepalive += 1
            return True

        if gap < self.min_interval_s:
            # 内容变了但来得太密：这次先压住，下一次（间隔够了）自然会带上最新内容
            self.suppressed += 1
            return False

        self._last[sid] = (sig, now)
        self.sent += 1
        return True

    def touch(self, sid: str, obj: dict, now: float) -> None:
        """把某条消息登记为"已经发过"（例如新面板连上时补发的那条）。"""
        self._last[sid] = (signature(obj), now)

    def forget(self, sid: str) -> None:
        self._last.pop(sid, None)

    def stats(self) -> dict:
        total = self.sent + self.suppressed
        return {
            "sent": self.sent,
            "suppressed": self.suppressed,
            "keepalive": self.keepalive,
            "ratio": (self.suppressed / total) if total else 0.0,
        }
