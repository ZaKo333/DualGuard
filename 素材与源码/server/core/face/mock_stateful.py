"""有状态人脸后端的参考实现 + 联调靶子。

它的分数没有意义（`p_fake` 只是像素哈希 + 帧号的微扰），存在的目的是把
**有状态接线**跑通、并且给别人一个照抄的样板：

    SHENYING_FACE_BACKEND=plugin
    SHENYING_FACE_PLUGIN=server.core.face.mock_stateful:analyze

要照抄的三件事：
1. 模块级 `STATEFUL = True`（验收脚本据此跳过"同帧两次一致"）；
2. 用 `meta["session_id"]` + `meta["frame_idx"]` 维护自己的时序窗口，
   **不要**用 `seq`（那是人脸/音频共用的包计数器，音频包也会 +1）；
3. 提供 `reset(session_id)` 清窗口——服务端在会话结束时调用。
"""

from __future__ import annotations

import hashlib

import numpy as np

STATEFUL = True

# session_id -> 最近若干帧的哈希值，模拟"时序窗口"
_WINDOWS: dict[str, list[float]] = {}
_WINDOW = 5


def analyze(frame_bgr, meta: dict) -> dict:
    sid = str((meta or {}).get("session_id", "-"))
    idx = int((meta or {}).get("frame_idx", 0))
    gap = bool((meta or {}).get("seq_gap", False))

    digest = hashlib.md5(np.ascontiguousarray(frame_bgr).tobytes()).digest()
    base = digest[0] / 255.0
    win = _WINDOWS.setdefault(sid, [])
    win.append(base)
    del win[:-_WINDOW]
    # 时序支路：窗口内均值把分数往中间拉，越久越稳（纯示意）
    smooth = float(np.mean(win)) if win else base
    p = float(np.clip(0.5 * base + 0.5 * smooth, 0.0, 1.0))

    return {
        "p_fake": round(p, 4),
        "conf": 0.5,
        "note": f"[MOCK-STATEFUL] session={sid} frame_idx={idx} "
                f"window={len(win)} gap={'有' if gap else '无'}",
        "mock": True,
        "frame_idx": idx,
        "seq_gap": gap,
    }


def reset(session_id: str | None = None) -> None:
    if session_id is None:
        _WINDOWS.clear()
    else:
        _WINDOWS.pop(str(session_id), None)
