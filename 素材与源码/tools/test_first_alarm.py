# -*- coding: utf-8 -*-
"""首警打点（first_alarm_ms / first_frame_high_ms）的确定性测试。

2号 2026-12-08 18:40 定案的口径：
    · `first_alarm_ms` —— 会话内**第一次**融合结论变成 high 的时间（对外，进账本）
    · `first_frame_high_ms` —— 人脸这一批分数第一次 ≥ 告警阈值的时刻（只做内部指标）
    · 没发生过必须是 `None`，不能写 0（"没告警"和"0 毫秒就告警"是两件事）

这里不起真模型：把 VoteGate 与 Fuser.update 换成脚本化的假货，直接看打点行为。
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from server.core.fusion import FusionConfig  # noqa: E402
from server.core.session import Session  # noqa: E402

_fails: list[str] = []
_checks = 0


def check(cond: bool, name: str) -> bool:
    global _checks
    _checks += 1
    if not cond:
        _fails.append(name)
        print(f"  [FAIL] {name}")
    return bool(cond)


class StubChain:
    """Session 只用到 chain.analyzer.reset()（close 时）；给个空壳就够。"""

    class analyzer:  # noqa: N801
        @staticmethod
        def reset(*_a, **_k) -> None:
            return None


def make_session(script: list[dict], face_scores: list[float]) -> Session:
    """script：每次投票 fuser.update 返回的 fused；face_scores：每次 payload 的人脸分。"""
    ses = Session("t-" + str(id(script)), StubChain(), FusionConfig())  # type: ignore[arg-type]
    ses.gate.due = lambda now=None: True                 # type: ignore[assignment]
    it = iter(zip(script, face_scores))

    def take():
        fused, fp = next(it)
        return {"face": fp, "audio": None, "quality": {}, "rounds": 1}

    ses.gate.take = take                               # type: ignore[assignment]
    updates = {"n": 0}

    def update(*_a, **_k):
        fused, _fp = script[min(updates["n"], len(script) - 1)], None
        updates["n"] += 1
        return (dict(fused), str(fused.get("level")) == "high")

    ses.fuser.update = update                          # type: ignore[assignment]
    return ses


def test_never_alarm() -> None:
    print("\n[1] 一直正常 → 两个打点都是 None")
    ses = make_session([{"level": "low", "p": 0.2}, {"level": "grey", "p": 0.6}], [0.2, 0.6])
    ses._tick_vote()
    ses._tick_vote()
    check(ses.first_alarm_ms is None, "没高危过 → first_alarm_ms=None")
    check(ses.first_frame_high_ms is None, "人脸没到过阈值 → first_frame_high_ms=None")
    snap = ses.summary()
    check("first_alarm_ms" in snap and "first_frame_high_ms" in snap, "summary 里带这两个键")


def test_first_alarm_once() -> None:
    print("\n[2] 第一次 high 记一次，之后进出不重记")
    ses = make_session(
        [{"level": "low", "p": 0.2}, {"level": "high", "p": 0.9},
         {"level": "low", "p": 0.3}, {"level": "high", "p": 0.95}],
        [0.2, 0.9, 0.3, 0.95],
    )
    time.sleep(0.01)
    ses._tick_vote()          # low
    first_frame = ses.first_frame_high_ms
    check(first_frame is None, "第一票 low，人脸分 0.2 不触发帧级打点")
    ses._tick_vote()          # high
    t1 = ses.first_alarm_ms
    check(isinstance(t1, int) and t1 >= 0, "第二次投票出 high → first_alarm_ms 是整数毫秒")
    check(isinstance(ses.first_frame_high_ms, int) and ses.first_frame_high_ms >= 0,
          "同一票有人脸 0.9 → first_frame_high_ms 也被记下")
    time.sleep(0.02)
    ses._tick_vote()          # low
    ses._tick_vote()          # high again
    check(ses.first_alarm_ms == t1, "再次 high 不覆盖第一次的时间")
    check(ses.first_frame_high_ms <= ses.first_alarm_ms,
          "帧级越线不晚于首警（同一批里先有分、后有结论）")


def test_high_without_face() -> None:
    print("\n[3] 只有音频/复核触发的高危 → 首警有、帧级越线没有")
    ses = make_session([{"level": "high", "p": 0.1}], [0.1])
    ses._tick_vote()
    check(isinstance(ses.first_alarm_ms, int), "高危结论记了首警")
    check(ses.first_frame_high_ms is None, "人脸分只有 0.1 → 帧级打点仍为 None")


def main() -> int:
    test_never_alarm()
    test_first_alarm_once()
    test_high_without_face()
    print("\n" + "=" * 60)
    if _fails:
        print(f"失败 {len(_fails)} / 共 {_checks}：")
        for f in _fails:
            print("  -", f)
        return 1
    print(f"全部通过 {_checks}/{_checks}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
