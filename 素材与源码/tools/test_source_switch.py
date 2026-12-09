"""换源状态机自测（P0-a / P0-b / P0-c，2号 2026-12-09 10:58 指派）。

用法：`python tools\test_source_switch.py`
用假时钟把"会议内 / 会议外 × 静音多久 × 试听成没成"全跑一遍——真机验这四条
得把腾讯会议开开关关，十分钟也就够验一条。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server.core.audio_source import (  # noqa: E402
    COOLDOWN_S,
    FAILED_PROBE_RETRY_S,
    LOOPBACK,
    MIC,
    PROBE_AFTER_S,
    PROBE_WINDOW_S,
    SILENCE_SWITCH_S,
    SourceSwitcher,
)

_fail = 0
_pass = 0


def check(cond: bool, name: str, extra: str = "") -> None:
    global _fail, _pass
    if cond:
        _pass += 1
        print(f"  [OK] {name}")
    else:
        _fail += 1
        print(f"  [XX] {name}{('  ' + extra) if extra else ''}")


def run(sw: SourceSwitcher, seconds: float, *, loud_from: float | None = None,
        in_meeting: bool = False, step: float = 0.01, t0: float = 0.0) -> list:
    """推进假时钟，返回期间发生的换源 `[(时刻, 目标, 原因)]`。

    `loud_from` 给了就表示"从这一刻起一直在说话"，None 表示全程静音。
    """
    events = []
    t = t0
    end = t0 + seconds
    while t < end:
        loud = loud_from is not None and t >= loud_from
        target, reason = sw.feed(loud=loud, now=t, in_meeting=in_meeting)
        if target:
            events.append((round(t, 2), target, reason))
            sw.apply(target, t)
        t += step
    return events


def main() -> int:
    print("一、P0-c：显式源一条道走到底")
    sw = SourceSwitcher("loopback", now=0.0)
    ev = run(sw, 60.0, in_meeting=False)
    check(ev == [], "`--source loopback` 会议外静音 60 秒：不切", str(ev))
    check(sw.current == LOOPBACK, "current 仍是 loopback", sw.current)

    sw = SourceSwitcher("mic", now=0.0)
    ev = run(sw, 120.0, in_meeting=False)
    check(ev == [], "`--source mic` 静音 120 秒：不试听回环", str(ev))

    print("二、P0-a：会议内不切")
    sw = SourceSwitcher("auto", now=0.0)
    ev = run(sw, 60.0, in_meeting=True)
    check(ev == [], "auto + 会议内静音 60 秒：不切（验收③）", str(ev))
    check(sw.current == LOOPBACK, "current 仍是 loopback", sw.current)
    check("会议内" in sw.last_note, "last_note 说明是会议内", sw.last_note)

    print("三、P0-a：会议外 6 秒切麦克风")
    sw = SourceSwitcher("auto", now=0.0)
    ev = run(sw, 60.0, in_meeting=False)
    check(len(ev) >= 1 and ev[0][1] == MIC, "auto + 会议外静音：切到 mic（验收②）", str(ev))
    check(6.0 <= ev[0][0] <= SILENCE_SWITCH_S + 0.2, f"切换点在 {SILENCE_SWITCH_S}s 附近", str(ev[0]))
    check(ev[0][2] == "silence_outside_meeting", "原因是 silence_outside_meeting", ev[0][2])

    print("四、P0-b：15 秒试听 → 有声音就切回且 30 秒内不再动")
    sw = SourceSwitcher("auto", now=0.0)
    ev1 = run(sw, 7.0, in_meeting=False)          # 先切到 mic
    check(ev1 and ev1[-1][1] == MIC, "先切到 mic", str(ev1))
    # 切完后静音到 15 秒，试听窗口一开始就有人说话（盖住那 2 秒）
    t_mic = ev1[-1][0]
    ev2 = run(sw, PROBE_AFTER_S + 3.0, loud_from=t_mic + PROBE_AFTER_S,
              in_meeting=False, t0=t_mic)
    check(any(e[1] == LOOPBACK for e in ev2), "试听到电平 → 切回 loopback（验收④）", str(ev2))
    t_back = next(e[0] for e in ev2 if e[1] == LOOPBACK)
    cooldown = sw.cooldown_until
    # 回环又被静音 6 秒 → 还是该切麦克风（冷却只挡"再试听"，不该挡静音切换）
    ev3 = run(sw, SILENCE_SWITCH_S + 4.0, in_meeting=False, t0=t_back)
    check(any(e[1] == MIC for e in ev3), "切回后再静音 6 秒仍切麦克风（冷却不挡静音切换）", str(ev3))
    t_mic2 = next(e[0] for e in ev3 if e[1] == MIC)
    ev4 = run(sw, 40.0, in_meeting=False, t0=t_mic2)
    probes = [e for e in ev4 if e[2] == "probe_loopback"]
    check(bool(probes) and probes[0][0] >= cooldown - 0.01,
          "下一次试听不早于 30 秒冷却（防来回跳）",
          f"probes={probes} cooldown={cooldown}")

    print("五、P0-b：试听没声音 → 回麦克风，一个来回")
    sw = SourceSwitcher("auto", now=0.0)
    ev1 = run(sw, 7.0, in_meeting=False)
    t_mic = ev1[-1][0]
    ev2 = run(sw, PROBE_AFTER_S + PROBE_WINDOW_S + 1.0, in_meeting=False, t0=t_mic)
    check(any(e[1] == LOOPBACK for e in ev2), "到点去试听回环", str(ev2))
    check(any(e[1] == MIC and e[2] == "probe_failed" for e in ev2), "试听失败回 mic", str(ev2))
    back_forth = [e for e in ev2 if e[1] in (LOOPBACK, MIC)]
    check(len(back_forth) == 2, "这一轮只来回一次", str(back_forth))
    # 失败后再等 30 秒冷却，期间不应再试听
    t_fail = next(e[0] for e in ev2 if e[2] == "probe_failed")
    ev3 = run(sw, 20.0, in_meeting=False, t0=t_fail)
    check(ev3 == [], "失败后 20 秒内不再试听", str(ev3))

    print("六、边界")
    sw = SourceSwitcher("auto", now=0.0)
    check(sw.feed(loud=False, now=SILENCE_SWITCH_S - 0.1, in_meeting=False) == (None, ""),
          "5.9 秒不切（阈值是 >6s）")
    check(sw.feed(loud=False, now=SILENCE_SWITCH_S + 0.05, in_meeting=False)[0] == MIC,
          "6.05 秒才切")
    sw2 = SourceSwitcher("auto", now=0.0)
    sw2.apply(MIC, 1.0)
    check(sw2.state(2.0)["audio_source"] == MIC and sw2.state(2.0)["probe_in_s"] == 14.0,
          "state() 给出 probe_in_s", str(sw2.state(2.0)))
    sw3 = SourceSwitcher("bogus-source", now=0.0)
    check(sw3.current == MIC and sw3.auto is False, "非法 source 当 mic 处理、不自动切")

    print("七、P0-d：会议里试听没声音，不许回麦克风")
    sw = SourceSwitcher("auto", now=0.0)
    sw.apply(MIC, 0.0)                       # 假装已经在麦克风上，15 秒后试听
    ev = run(sw, 18.0, in_meeting=True, t0=0.0)     # 只跑到试听窗口刚过（note 还没被后续分支覆盖）
    check(any(e[1] == LOOPBACK for e in ev), "到点去试听回环", str(ev))
    check(not any(e[1] == MIC and e[2] == "probe_failed" for e in ev),
          "试听没声音也不回麦克风（会议里听对方优先）", str(ev))
    check(sw.current == LOOPBACK, "current 停在 loopback", sw.current)
    check("会议里" in sw.last_note, "last_note 说明是会议里", sw.last_note)
    ev2 = run(sw, 120.0, in_meeting=True, t0=18.0)
    check(ev2 == [], "再静音 120 秒也不来回跳", str(ev2))

    print("八、P0-d：会议外试听失败后重试间隔拉长到 45 秒")
    sw = SourceSwitcher("auto", now=0.0)
    sw.apply(MIC, 0.0)
    ev = run(sw, 200.0, in_meeting=False, t0=0.0)
    probes = [e for e in ev if e[2] == "probe_loopback"]
    check(len(probes) >= 2, "200 秒内至少试听两次", str(probes))
    if len(probes) >= 2:
        gap = probes[1][0] - probes[0][0]
        check(FAILED_PROBE_RETRY_S - 0.5 <= gap <= FAILED_PROBE_RETRY_S + PROBE_WINDOW_S + 0.5,
              f"第二次试听在第一次后 {FAILED_PROBE_RETRY_S:.0f} 秒左右（实测 {gap:.1f}s）", str(probes))

    print(f"\n结果：{_pass} 通过 / {_fail} 失败")
    return 0 if _fail == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
