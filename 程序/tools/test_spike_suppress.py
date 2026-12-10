"""T13：尖峰抑制（框错位/手挡脸）的判据契约。

靶子来自 3号 的 p08 排查：同一个人 18 帧里 3 帧（手挡住下巴）被框成 215px 的"脸"，
判定头给 +3.83；其余 15 帧都低。2号 把这类叫"模式 B：补丁里是看起来像脸的非脸"，
补丁内再检脸抓不到（换框 0 帧），只能靠时间维度的记忆。

规则三条同时成立才算尖峰：
  1. 本轮 p ≥ 0.75
  2. 30 秒内出现过真人结论（p ≤ exit_p = 0.50）
  3. 相对上一轮涨幅 ≥ 0.25

任何一条不成立都放行——漏一次误报，比压掉一次真检出便宜。

跑法：python tools/test_spike_suppress.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.core.session import (  # noqa: E402
    SPIKE_ENTER_P,
    SPIKE_MIN_JUMP,
    SPIKE_WINDOW_S,
    is_spike,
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


def main() -> int:
    now = 1000.0

    # ---- 常量锁定
    check("窗口 30 秒", SPIKE_WINDOW_S == 30.0, f"→ {SPIKE_WINDOW_S}")
    check("跳变门限 0.25", SPIKE_MIN_JUMP == 0.25, f"→ {SPIKE_MIN_JUMP}")
    check("高分门限 0.75", SPIKE_ENTER_P == 0.75, f"→ {SPIKE_ENTER_P}")

    # ---- 典型尖峰：0.30 → 0.83，跳 +0.53
    hist = [(now - 3, 0.30), (now - 6, 0.28)]
    check("典型尖峰被识别", is_spike(hist, 0.83, now, exit_p=0.50) is True)

    # ---- 三条规则各自的否决面
    check("分数不够高（0.60）不算尖峰",
          is_spike([(now - 3, 0.30)], 0.60, now, exit_p=0.50) is False)
    check("窗口内没有真人结论（全高）不算尖峰",
          is_spike([(now - 3, 0.80), (now - 6, 0.85)], 0.88, now, exit_p=0.50) is False)
    check("涨幅不足（0.60→0.78，+0.18）不算尖峰",
          is_spike([(now - 3, 0.60)], 0.78, now, exit_p=0.50) is False)
    check("没有历史（第一次就给高分）不算尖峰",
          is_spike([], 0.90, now, exit_p=0.50) is False)
    check("真人结论太旧（40 秒前）不算尖峰",
          is_spike([(now - 40, 0.20)], 0.90, now, exit_p=0.50) is False)

    # ---- 不该误伤的情形
    check("连续高分（0.80→0.85，跳 0.05）不算尖峰",
          is_spike([(now - 3, 0.80)], 0.85, now, exit_p=0.50) is False)
    check("真人一直低（0.30→0.32）不算尖峰",
          is_spike([(now - 3, 0.30)], 0.32, now, exit_p=0.50) is False)
    check("真人 0.49 → 高分 0.80（+0.31）算尖峰（0.49 是真人侧）",
          is_spike([(now - 3, 0.49)], 0.80, now, exit_p=0.50) is True)

    # ---- 边界
    check("恰好 0.75 且跳 0.50 → 算（≥ 边界含）",
          is_spike([(now - 2, 0.25)], 0.75, now, exit_p=0.50) is True)
    check("恰好跳 0.25 → 算（≥ 边界含）",
          is_spike([(now - 2, 0.50)], 0.75, now, exit_p=0.50) is True)
    check("跳 0.24 → 不算",
          is_spike([(now - 2, 0.51)], 0.75, now, exit_p=0.50) is False)
    check("历史里混着高低，只看窗口内",
          is_spike([(now - 100, 0.10), (now - 5, 0.30)], 0.90, now, exit_p=0.50) is True)

    # ---- 脏输入
    check("p_now 是 None → 不算", is_spike([(now - 3, 0.3)], None, now) is False)
    check("p_now 是字符串数字也能算",
          is_spike([(now - 3, 0.3)], "0.88", now, exit_p=0.50) is True)

    total = len(CASES)
    bad = len(FAILED)
    print()
    print("=" * 62)
    if bad:
        print(f"失败 {bad} / 共 {total}：{', '.join(FAILED)}")
        return 1
    print(f"全部通过 {total}/{total}：尖峰抑制的三条规则已被锁住")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
