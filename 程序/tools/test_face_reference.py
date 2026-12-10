"""T12：90~130px 只参考不告警 —— 边界契约。

这套边界（`face_tier` / `should_vote`）同时决定三件事，任何一处改动都会影响
"会不会拿糊脸给人扣帽子"，所以单独锁死：

  1. 界面文案（`client/ui.py` 按 tier 选句子）
  2. 服务端有没有把它送进模型（<90 不送）
  3. 复核结论投不投票、能不能触发告警（`should_vote`）

数值依据（2026-12-04 真机，同一个人）：
    face_px 113~133 → p 0.24~0.47
    face_px 151     → p 0.86（三批 0.861/0.832/0.770，×0.9 后 0.75 ≥ 0.70 → 误报高危）
100~130px 是复检裁剪把脸放大后的插值结果，模型看到的是"被平滑的脸"，
正好和"合成脸"同向 —— 所以宁可显示分数、不进告警。

跑法：python tools/test_face_reference.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.core.session import (  # noqa: E402
    ALARM_MIN_FACE_PX,
    SMALL_FACE_PX,
    TINY_FACE_PX,
    face_tier,
    should_vote,
)

CASES = []
FAILED = []


def check(name: str, cond: bool, detail: str = "") -> None:
    CASES.append(name)
    if cond:
        print(f"[ OK ] {name}")
    else:
        FAILED.append(name)
        print(f"[FAIL] {name} {detail}")


def eq(name: str, got, want) -> None:
    check(name, got == want, f"→ got={got!r} want={want!r}")


def main() -> int:
    # ---- 边界常量本身：写死在这里防止有人悄悄挪线
    eq("SMALL_FACE_PX 仍是 90", SMALL_FACE_PX, 90)
    eq("ALARM_MIN_FACE_PX 是 130", ALARM_MIN_FACE_PX, 130)
    eq("TINY_FACE_PX 仍是 160", TINY_FACE_PX, 160)

    # ---- face_tier 四档 + 边界两侧
    eq("0px → unknown（客户端没量到尺寸）", face_tier(0), "unknown")
    eq("89px → too_small", face_tier(89), "too_small")
    eq("90px → reference（下沿含）", face_tier(90), "reference")
    eq("129px → reference", face_tier(129), "reference")
    eq("130px → small（上沿不含）", face_tier(130), "small")
    eq("159px → small", face_tier(159), "small")
    eq("160px → ok", face_tier(160), "ok")
    eq("512px → ok", face_tier(512), "ok")
    eq("字符串数字也能解析", face_tier("128"), "reference")
    eq("垃圾输入 → unknown", face_tier("abc"), "unknown")
    eq("None → unknown", face_tier(None), "unknown")

    # ---- should_vote：这是"能不能告警"的唯一闸门
    check("89px 不投票（根本没判）", should_vote(89) is False)
    check("90px 不投票（T12 的核心）", should_vote(90) is False)
    check("113px 不投票（12-04 误报的那一档）", should_vote(113) is False)
    check("129px 不投票（边界内侧）", should_vote(129) is False)
    check("130px 投票（边界外侧）", should_vote(130) is True)
    check("151px 投票（12-04 飙 0.86 的那一档，仍参与）", should_vote(151) is True)
    check("0px 不投票（没量到尺寸时不冒险）", should_vote(0) is False)

    # ---- 单调性：尺寸变大，档位不能倒退（防止改边界时写出非单调判断）
    order = {"unknown": -1, "too_small": 0, "reference": 1, "small": 2, "ok": 3}
    seq = [face_tier(p) for p in (0, 1, 60, 89, 90, 100, 129, 130, 159, 160, 1000)]
    ranks = [order[t] for t in seq]
    check("档位随尺寸单调不减", ranks == sorted(ranks), f"→ {seq}")

    total = len(CASES)
    bad = len(FAILED)
    print()
    print("=" * 62)
    if bad:
        print(f"失败 {bad} / 共 {total}：{', '.join(FAILED)}")
        return 1
    print(f"全部通过 {total}/{total}：90~130px 只参考不告警的边界已被锁住")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
