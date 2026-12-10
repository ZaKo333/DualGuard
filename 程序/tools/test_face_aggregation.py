"""批内 p75 + 跨批中位数的聚合契约（2026-12-01）。

为什么要这两道聚合：离线 392 批真人样本里，单帧 max 能到 0.87，而批 p75 的 p99
只有 0.710——直接拿"这一批的分"进融合，真人会随机越线报警。
"""
from __future__ import annotations

import sys
from collections import deque
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server.core.recheck import _percentile  # noqa: E402
from server.core.session import Session  # noqa: E402

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    (PASS if cond else FAIL).append(f"{name}{(' — ' + detail) if detail and not cond else ''}")


def make_session(maxlen: int = 3) -> Session:
    """绕过重依赖，只装配这个被测方法要用的字段。"""
    s = Session.__new__(Session)
    s._face_hist = deque(maxlen=maxlen)
    s._face_smoothed = None
    s._face_round = 0
    return s


def main() -> int:
    # 1. 批内 p75：8 帧里一帧 0.87、其余 0.1，p75 必须还是 0.1（不能被尖峰带走）
    v = [0.1] * 7 + [0.87]
    check("p75 抗单帧尖峰", abs(_percentile(v, 0.75) - 0.1) < 1e-9, str(_percentile(v, 0.75)))
    check("p75 与 max 不同", _percentile(v, 0.75) < max(v))

    # 2. 线性插值口径：4 个点的 p75 = 第 3.25 个
    check("p75 插值", abs(_percentile([0.0, 1.0, 2.0, 3.0], 0.75) - 2.25) < 1e-9,
          str(_percentile([0.0, 1.0, 2.0, 3.0], 0.75)))
    check("空输入返回 None", _percentile([], 0.75) is None,
          "空列表应返回 None 而不是崩")
    check("单点返回自身", _percentile([0.42], 0.75) == 0.42, str(_percentile([0.42], 0.75)))

    # 3. 跨批中位数：单批 0.85 的尖峰被前两批 0.1 压住
    s = make_session()
    seq = [0.10, 0.10, 0.85]
    got = [s._smooth_face({"round_id": i + 1, "p_batch": p}) for i, p in enumerate(seq)]
    check("第一批用自身", abs(got[0] - 0.10) < 1e-9, str(got))
    check("第二批取中位", abs(got[1] - 0.10) < 1e-9, str(got))
    check("第三批尖峰被压住", abs(got[2] - 0.10) < 1e-9, str(got))

    # 4. 同一轮重复读到（12fps 每帧都会读 latest）不能重复入队
    s2 = make_session()
    s2._smooth_face({"round_id": 7, "p_batch": 0.9})
    again = s2._smooth_face({"round_id": 7, "p_batch": 0.9})
    check("同轮不重复入队", len(s2._face_hist) == 1 and abs(again - 0.9) < 1e-9,
          f"len={len(s2._face_hist)} got={again}")

    # 5. 没有 p_batch 时退回 p_fake（老后端没有 per_frame）
    s3 = make_session()
    got3 = s3._smooth_face({"round_id": 1, "p_fake": 0.33})
    check("缺 p_batch 退回 p_fake", abs(got3 - 0.33) < 1e-9, str(got3))

    # 6. 窗口只保留最近 N 批：连续 5 批 0.9 之后来一批 0.1，中位数仍应是 0.9（未立刻翻）
    s4 = make_session(3)
    for i in range(5):
        s4._smooth_face({"round_id": i + 1, "p_batch": 0.9})
    slow = s4._smooth_face({"round_id": 99, "p_batch": 0.10})
    check("3 批窗口不立刻翻转", abs(slow - 0.9) < 1e-9, str(slow))

    # 7. 真翻：再来两批 0.1 之后中位数应变成 0.1
    s4._smooth_face({"round_id": 100, "p_batch": 0.10})
    flipped = s4._smooth_face({"round_id": 101, "p_batch": 0.10})
    check("持续走低会翻转", abs(flipped - 0.10) < 1e-9, str(flipped))

    print(f"\n{'=' * 60}")
    print(f"PASS {len(PASS)} / {len(PASS) + len(FAIL)}")
    for p in PASS:
        print(f"  [ok] {p}")
    for f in FAIL:
        print(f"  [FAIL] {f}")
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
