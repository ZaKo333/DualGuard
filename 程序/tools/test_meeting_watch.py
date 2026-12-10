# -*- coding: utf-8 -*-
"""`server/core/meeting_watch.py` 的确定性测试（不需要真的开会）。

跑法：python tools\\test_meeting_watch.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server.core.meeting_watch import (  # noqa: E402
    CALL_TITLE_HINTS,
    KNOWN_APPS,
    MeetingState,
    MeetingWatcher,
    counts_as_meeting,
    WindowInfo,
    classify,
)

_n = 0
_bad: list[str] = []


def check(cond, name: str) -> None:
    global _n
    _n += 1
    if not cond:
        _bad.append(name)
        print(f"[FAIL] {name}")


def clock_from(box: list[float]):
    return lambda: box[0]


def main() -> int:
    print("== 分类 ==")
    ok, app, title = classify([WindowInfo("wemeetapp.exe", "蒸汽机车的快速会议")])
    check(ok and app == "腾讯会议" and title == "蒸汽机车的快速会议", "通话窗（快速会议）→ 候选")
    ok, _, _ = classify([WindowInfo("wemeeting.exe", "腾讯会议")])
    check(not ok, "只剩主窗「腾讯会议」→ 非通话（已启动未入会）")
    ok, app, _ = classify([WindowInfo("wemeeting.exe", "腾讯会议"),
                           WindowInfo("wemeeting.exe", "A的快速会议")])
    check(ok and app == "腾讯会议", "同平台多窗时优先取带通话线索的那个")
    ok, app, _ = classify([WindowInfo("wechatappex.exe", "视频通话")])
    check(ok and app == "微信", "微信视频在小程序进程里也能认出来")
    ok, _, _ = classify([WindowInfo("explorer.exe", "文件资源管理器")])
    check(not ok, "无关进程不算候选")
    check("快速会议" in CALL_TITLE_HINTS and "会议中" in CALL_TITLE_HINTS, "通话线索表含关键项")
    check(KNOWN_APPS["wemeetapp.exe"] == "腾讯会议", "进程名映射大小写统一为小写")

    print("== 防抖：连续 2 次才进监控 ==")
    t = [0.0]
    w = MeetingWatcher(probe=lambda: [WindowInfo("wemeetapp.exe", "A的快速会议")],
                       clock=clock_from(t))
    t[0] += 3.0
    check(w.poll().active is False, "第 1 次轮询不激活")
    t[0] += 3.0
    s = w.poll()
    check(s.active is True and s.app == "腾讯会议", "第 2 次轮询才激活")
    check(s.source == "known", "来源标 known")
    t[0] += 3.0
    check(w.poll().since_s >= 2.9, "since_s 从激活那一刻算")

    print("== 进程消失但仍在出声：继续监控、来源降级 ==")
    t2 = [0.0]
    w2 = MeetingWatcher(probe=lambda: [WindowInfo("wemeetapp.exe", "A的快速会议")],
                        clock=clock_from(t2))
    t2[0] += 3.0
    w2.poll()
    t2[0] += 3.0
    w2.poll()
    for _ in range(3):
        t2[0] += 1.0
        w2.note_audio(-25.0, now=t2[0])
    w2.probe = lambda: []
    t2[0] += 1.0
    s = w2.poll()
    check(s.active is True, "还在出声 → 不退出")
    check(s.source == "unknown" and s.app == "未知", "来源降级为 unknown，不再自称腾讯会议")

    print("== 未知会议兜底 ==")
    t3 = [0.0]
    w3 = MeetingWatcher(probe=lambda: [], clock=clock_from(t3))
    for _ in range(2):
        t3[0] += 1.0
        w3.note_audio(-30.0, now=t3[0])
    check(w3.poll().active is False, "人声不足 3 秒不进未知会议")
    t3[0] += 1.0
    w3.note_audio(-30.0, now=t3[0])
    check(w3.poll().active is False, "连续人声 2 秒（1s→3s）仍不够")
    t3[0] += 1.0
    w3.note_audio(-30.0, now=t3[0])
    s = w3.poll()
    check(s.active is True and s.source == "unknown" and s.app == "未知", "人声满 3 秒 → 未知会议")
    check(s.title == "", "未知会议没有标题")

    print("== 退出 ==")
    t3[0] += 3.0
    check(w3.poll().active is True, "人声刚停（3 秒）还不退出")
    t3[0] += 18.0
    s = w3.poll()
    check(s.active is False and s.app == "" and s.source == "", "无声满 20 秒 → 回 idle")

    print("== 静音不算人声 ==")
    t4 = [0.0]
    w4 = MeetingWatcher(probe=lambda: [], clock=clock_from(t4))
    for _ in range(6):
        t4[0] += 1.0
        w4.note_audio(-70.0, now=t4[0])   # 低于 -50 dBFS
    check(w4.poll().active is False, "环境噪声不算人声")

    print("== 枚举异常不炸 ==")
    def boom():
        raise RuntimeError("枚举失败")
    t5 = [0.0]
    w5 = MeetingWatcher(probe=boom, clock=clock_from(t5))
    t5[0] += 3.0
    s = w5.poll()
    check(s.active is False and "无候选" in s.reason, "probe 抛异常按无候选处理")

    print("== current() 形状 ==")
    d = w2.current().to_dict()
    check(set(d) == {"active", "app", "title", "since_s", "source"}, "to_dict 只有 5 个契约字段")
    check(isinstance(d["since_s"], float), "since_s 是数字（保留 1 位）")

    print("== reset ==")
    w2.reset()
    check(w2.current().active is False, "reset 后回到未激活")
    t6 = [0.0]
    w6 = MeetingWatcher(probe=lambda: [WindowInfo("wemeetapp.exe", "A的快速会议")], clock=clock_from(t6))
    t6[0] += 3.0
    w6.poll()
    t6[0] += 3.0
    check(w6.poll().active is True, "reset 用例前置：先激活")

    print("== counts_as_meeting：unknown 不算会议（默认） ==")
    known = MeetingState(active=True, app="腾讯会议", source="known")
    unknown = MeetingState(active=True, app="未知", source="unknown")
    off = MeetingState(active=False, source="")
    check(counts_as_meeting(known) is True, "known 算会议")
    check(counts_as_meeting(unknown) is False, "unknown 默认不算会议（否则任何声音都开门控）")
    check(counts_as_meeting(unknown, allow_unknown=True) is True,
          "allow_unknown=True 时恢复旧行为（SHENYING_GATE_UNKNOWN_MEETING=1）")
    check(counts_as_meeting(off) is False, "没会议不算")
    check(counts_as_meeting(None) is False, "None 不炸、不算会议")

    total = _n
    if _bad:
        print(f"\n失败 {len(_bad)}/{total}：")
        for x in _bad:
            print("  -", x)
        return 1
    print(f"\n全部 {total} 项通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
