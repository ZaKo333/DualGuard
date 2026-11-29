"""真人活体：一次性准入闸。

设计取舍（2026-11-29 重构）：
活体不是"每帧都要背的状态机"。一次性挑战（张嘴 + 双转头，约 8 秒）通过后，
会话上只留一个布尔标记，之后不再和活体服务交互、不再分片上传帧。

为什么不做常驻状态机：
- 每帧带 challenge_id / next_idx 会让主链路（12fps 的鉴伪）背上无关状态；
- 演示时一旦卡住就是全链路卡住；
- 失败也不该阻断鉴伪——"活体没做"是一个标签，不是一个错误。

失败与超时都只记标记，由界面说清"未核验"，而不是替用户下结论。
"""

from __future__ import annotations

import base64
import json
import re
import time
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

STATUS_NONE = "none"          # 还没做过
STATUS_RUNNING = "running"    # 挑战进行中
STATUS_PASSED = "passed"      # 通过
STATUS_FAILED = "failed"      # 没通过（动作没做出来 / 照片回放 / 超时）

# 上游用 1xxx 业务码表示"这句话我听懂了，但这一次不合规"（2103 动作没做到、
# 2104 段序错、2105 挑战过期）。这类不算服务故障，真人练两次就能过。
_RETRY_PAT = re.compile(r"code=1\d{3}|未检测到|请重做|张到最大|不明显")


def _retryable(err: str) -> bool:
    return bool(_RETRY_PAT.search(err or ""))


@dataclass
class GateStatus:
    """一次性活体核验的结果。`passed` 三态：None=未核验，True/False=已核验。"""

    status: str = STATUS_NONE
    challenge_id: str = ""
    actions: list[str] = field(default_factory=list)
    next_idx: int = 0
    passed: bool | None = None
    reason: str = ""
    started_at: float = 0.0
    finished_at: float = 0.0
    frames_sent: int = 0

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "challenge_id": self.challenge_id,
            "actions": list(self.actions),
            "next_idx": self.next_idx,
            "passed": self.passed,
            "reason": self.reason,
            "frames_sent": self.frames_sent,
            "elapsed_s": round(
                (self.finished_at or time.time()) - self.started_at, 1
            ) if self.started_at else 0.0,
        }


class LivenessBackend(ABC):
    """对端 h5-realhuman（默认 :10090）的薄封装。"""

    name = "null"

    @property
    def available(self) -> bool:  # pragma: no cover
        return False

    @property
    def reason(self) -> str:  # pragma: no cover
        return ""

    @abstractmethod
    def start(self) -> dict:  # pragma: no cover
        """下发一次挑战，返回 {challenge_id, actions, flash_pattern}。"""

    @abstractmethod
    def segment(self, challenge_id: str, index: int, action: str,
                frames_b64: list[str]) -> dict:  # pragma: no cover
        """提交第 index 段动作帧。"""

    @abstractmethod
    def finalize(self, challenge_id: str) -> dict:  # pragma: no cover
        """结算，返回 {passed: bool, score: float|None, reason: str}。"""


class NullLiveness(LivenessBackend):
    name = "null"

    def __init__(self, reason: str = "活体服务未接入"):
        self._reason = reason

    @property
    def reason(self) -> str:
        return self._reason

    def start(self) -> dict:
        return {"error": self._reason}

    def segment(self, challenge_id: str, index: int, action: str,
                frames_b64: list[str]) -> dict:
        return {"error": self._reason}

    def finalize(self, challenge_id: str) -> dict:
        return {"error": self._reason}


class RemoteLiveness(LivenessBackend):
    """HTTP 客户端。所有调用都会阻塞，调用方负责丢进线程。"""

    name = "remote"

    def __init__(self, url: str, key: str = "", timeout_s: float = 10.0):
        self.url = url.rstrip("/")
        self.key = key
        self.timeout_s = float(timeout_s)
        self._last_error = ""

    @property
    def available(self) -> bool:
        return bool(self.url)

    @property
    def reason(self) -> str:
        return self._last_error or self.url

    # ---------------------------------------------------------------- http

    def _post(self, path: str, body: dict) -> dict:
        data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(
            self.url + path, data=data, method="POST",
            headers={"Content-Type": "application/json"},
        )
        if self.key:
            req.add_header("X-API-Key", self.key)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode("utf-8", "replace")[:200]
            except Exception:  # noqa: BLE001
                pass
            self._last_error = f"HTTP {e.code}: {detail}"
            return {"error": self._last_error}
        except Exception as e:  # noqa: BLE001
            self._last_error = f"{type(e).__name__}: {e}"
            return {"error": self._last_error}

    # ---------------------------------------------------------------- api

    def start(self) -> dict:
        resp = self._post("/api/liveness/challenge", {})
        if resp.get("error"):
            return {"error": resp["error"]}
        if resp.get("code") not in (0, None):
            return {"error": f"code={resp.get('code')} {resp.get('msg')}"}
        data = resp.get("data") or {}
        return {
            "challenge_id": data.get("challenge_id", ""),
            "actions": list(data.get("actions") or []),
            "flash_pattern": list(data.get("flash_pattern") or []),
        }

    def segment(self, challenge_id: str, index: int, action: str,
                frames_b64: list[str]) -> dict:
        resp = self._post("/api/liveness/segment", {
            "challenge_id": challenge_id, "index": int(index),
            "action": action, "frames": list(frames_b64),
        })
        if resp.get("error"):
            return {"error": resp["error"]}
        if resp.get("code") not in (0, None):
            return {"error": f"code={resp.get('code')} {resp.get('msg')}"}
        data = resp.get("data") or {}
        return {
            "ok": bool(data.get("ok")),
            "detected": bool(data.get("detected", data.get("ok"))),
            "done": bool(data.get("done")),
            "next_index": data.get("next_index"),
            "replay": bool(data.get("replay")),
            "reason": data.get("reason") or resp.get("msg") or "",
        }

    def finalize(self, challenge_id: str) -> dict:
        resp = self._post("/api/liveness", {"challenge_id": challenge_id,
                                            "finalize": True})
        if resp.get("error"):
            return {"error": resp["error"]}
        if resp.get("code") not in (0, None):
            return {"error": f"code={resp.get('code')} {resp.get('msg')}"}
        data = resp.get("data") or {}
        passed = data.get("passed")
        if passed is None:
            passed = data.get("live")
        return {
            "passed": None if passed is None else bool(passed),
            "score": data.get("score"),
            "reason": data.get("reason") or resp.get("msg") or "",
        }


class LivenessGate:
    """会话级的一次性闸门：持有挑战上下文，结算后只留布尔标记。"""

    def __init__(self, backend: LivenessBackend | None = None):
        self.backend = backend or NullLiveness()
        self.st = GateStatus()

    # ---------------------------------------------------------------- 状态
    @property
    def verified(self) -> bool | None:
        return self.st.passed

    def status(self) -> dict:
        out = self.st.to_dict()
        out["backend"] = self.backend.name
        out["available"] = bool(self.backend.available)
        return out

    # ---------------------------------------------------------------- 流程

    def start(self) -> dict:
        if not self.backend.available:
            self.st.status = STATUS_FAILED
            self.st.passed = False
            self.st.reason = self.backend.reason or "活体服务不可用"
            return {"error": self.st.reason, **self.status()}
        resp = self.backend.start()
        if resp.get("error"):
            self.st.status = STATUS_FAILED
            self.st.passed = False
            self.st.reason = resp["error"]
            self.st.finished_at = time.time()
            return {"error": resp["error"], **self.status()}
        self.st = GateStatus(
            status=STATUS_RUNNING,
            challenge_id=resp.get("challenge_id", ""),
            actions=list(resp.get("actions") or []),
            next_idx=0,
            started_at=time.time(),
        )
        return {"ok": True, **self.status()}

    def segment(self, index: int, action: str, frames_b64: list[str]) -> dict:
        if self.st.status != STATUS_RUNNING:
            return {"error": f"当前不在挑战中（status={self.st.status}）",
                    **self.status()}
        if index != self.st.next_idx:
            # 顺序错了直接告诉客户端该做第几段，别让它自己猜
            return {"error": f"段序不符，应提交 index={self.st.next_idx}",
                    **self.status()}
        resp = self.backend.segment(self.st.challenge_id, index, action, frames_b64)
        if resp.get("error"):
            err = str(resp["error"])
            if _retryable(err):
                # 上游"听懂了但这一遍没做到"（嘴没张到最大、头没转够）。
                # 这不是"你是假的"，而是"再来一次"——挑战必须活着，否则
                # 一次动作不到位就把整次核验判死，真人也很容易被误杀。
                self.st.reason = err
                return {"ok": False, "retry": True, "reason": err, **self.status()}
            self.st.status = STATUS_FAILED
            self.st.passed = False
            self.st.reason = err
            self.st.finished_at = time.time()
            return {"error": err, **self.status()}
        self.st.frames_sent += len(frames_b64)
        if resp.get("done") or (resp.get("next_index") is not None
                                and int(resp["next_index"]) >= len(self.st.actions)):
            return self._finalize()
        nxt = resp.get("next_index")
        self.st.next_idx = int(nxt) if nxt is not None else index + 1
        if not resp.get("ok"):
            self.st.reason = resp.get("reason") or "本段未通过"
        return {"ok": bool(resp.get("ok")), "reason": resp.get("reason") or "",
                **self.status()}

    def _finalize(self) -> dict:
        resp = self.backend.finalize(self.st.challenge_id)
        passed = resp.get("passed")
        self.st.finished_at = time.time()
        if resp.get("error"):
            self.st.status = STATUS_FAILED
            self.st.passed = False
            self.st.reason = resp["error"]
            return {"error": resp["error"], **self.status()}
        if passed is None:
            # 上游没给结论：就当没通过，但理由写清楚"没拿到结论"而不是"你是假的"
            self.st.status = STATUS_FAILED
            self.st.passed = False
            self.st.reason = resp.get("reason") or "上游未给出结论"
            return {"ok": False, **self.status()}
        self.st.passed = bool(passed)
        self.st.status = STATUS_PASSED if passed else STATUS_FAILED
        self.st.reason = resp.get("reason") or ("通过" if passed else "未通过")
        # 结算后销毁挑战上下文：后续不再和活体服务交互
        self.st.challenge_id = ""
        self.st.actions = list(self.st.actions)
        return {"ok": self.st.passed, **self.status()}

    def finalize(self) -> dict:
        """外部主动结算（REST 用）：等价于"最后一段已做完"。

        前端可能提前结束或由页面直接调，所以单独开一个公开入口；
        不在挑战中时原样返回状态，不当成错误。
        """
        if self.st.status != STATUS_RUNNING:
            return self.status()
        return self._finalize()

    def cancel(self, reason: str = "客户端取消") -> dict:
        if self.st.status == STATUS_RUNNING:
            self.st.status = STATUS_FAILED
            self.st.passed = False
            self.st.reason = reason
            self.st.finished_at = time.time()
            self.st.challenge_id = ""
        return self.status()


def encode_frames(jpegs: list[bytes]) -> list[str]:
    """把 JPEG 列表转成上游要的 base64 字符串数组。"""
    return [base64.b64encode(b).decode("ascii") for b in jpegs if b]


def parse_frames(payload: bytes) -> list[str]:
    """客户端把 base64 数组放在 payload 里（JSON），这里原样取出转发。"""
    if not payload:
        return []
    try:
        obj: Any = json.loads(payload.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return []
    frames = obj.get("frames") if isinstance(obj, dict) else None
    if not isinstance(frames, list):
        return []
    return [str(f) for f in frames if isinstance(f, str) and f]
