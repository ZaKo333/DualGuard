# -*- coding: utf-8 -*-
"""桌宠 `gate` 字段的契约测试（1号 12-10 17:00 定，2号 16:45 坑 A 的落点）。

页面要靠 `/api/pet/state` 的 `gate` 分清三种"看起来一样"的情况：
  1. 不在会议、根本没在听  → gate="not_in_meeting"
  2. 在听但没声音          → gate="in_meeting"，message 才是"还没听到声音"
  3. 门控被关掉一直在听    → gate="off"
  4. 只认不出会议、按放行  → gate="unknown_allowed"
字段缺失 = 老版本（页面显示"会议状态未上报"）。

这里只做**源码形状**断言（真的拉起 Qt 太重），运行时验证放在 `out/_probe_gate_state.py`。

跑法：python 程序\\tools\\test_gate_field.py
"""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve()
SRC = HERE.parent.parent if HERE.parent.name == "tools" else HERE.parent
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

MIC = (SRC / "tools" / "mic_cue.py").read_text(encoding="utf-8")
HUB = (SRC / "server" / "core" / "pet_hub.py").read_text(encoding="utf-8")

fails: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"  [OK] {name}")
    else:
        fails.append(name)
        print(f"  [FAIL] {name}{('  ' + detail) if detail else ''}")


print("一、文案表四态齐全")
for val, text in (
    ("in_meeting", "在会议里，正在监听"),
    ("not_in_meeting", "当前不在会议里，未开始监听"),
    ("unknown_allowed", "未识别到会议，按放行处理"),
    ("off", "门控已关闭"),
):
    check(f"GATE_MESSAGE[{val!r}] 文案", f'"{val}": "{text}' in MIC, "文案表里没有这一项")

print("二、`_gate_value()` 的四个返回值都写在源码里")
body = MIC.split("def _gate_value(self)", 1)[-1].split("\n    def ", 1)[0]
for val in ("off", "in_meeting", "unknown_allowed", "not_in_meeting"):
    check(f"返回 {val!r}", f'"{val}"' in body)
check("门控关掉先判 --no-meeting-gate", 'if not self._meeting_only:' in body)
check("认不出时读 SHENYING_GATE_UNKNOWN_MEETING", 'SHENYING_GATE_UNKNOWN_MEETING' in body)
check("异常兜底不抛（当作放行）", "except Exception" in body)

print("三、每条事件都带 gate")
check("《_enrich》收尾注入 gate", 'd["gate"] = self._gate_value()' in MIC)
_enrich = MIC.split("def _enrich(self", 1)[-1].split("\n    def ", 1)[0]
check("注入位置在 _enrich 里", 'd["gate"]' in _enrich)

print("四、门控态心跳：变化即推 + 周期补发（12-10 改成无条件周期，不再只挂在 on_block）")
check("有心跳计时", "_gate_pub_at" in MIC)
check("有 10 秒补发", "10.0" in MIC)
check("有心跳循环线程", "def _beat_loop" in MIC and "_beat_loop" in MIC.split("threading.Thread", 1)[-1])
check("on_block 里也走同一条心跳（节流版）", "self._beat_once()" in MIC)
check("on_block 不再每块强推（12-13 修 25Hz 灌爆 history）", "self._beat_once(force=True)" not in MIC)
check("告警期内不抢镜", "_last_alert_at" in MIC and "< 8.0" in MIC)
check("心跳事件里带 gate", '"gate": gate_now' in MIC)
check("心跳事件走 _enrich（否则丢 meeting/audio_source）",
      "self._enrich(d)" in MIC.split("def _beat_once", 1)[-1][:1200])

print("五、hub 侧不改也能透传")
check("hub 是整字典透传（gate 不会被吃掉）", "out = dict(self._latest)" in HUB)
check("空状态文案未变（页面对照表仍有效）", '"message": "还没听到声音"' in HUB)

print()
print(f"结论：{'PASS' if not fails else 'FAIL'}（{len(fails)} 条失败）")
if fails:
    print("失败用例：" + "、".join(fails))
sys.exit(0 if not fails else 1)
