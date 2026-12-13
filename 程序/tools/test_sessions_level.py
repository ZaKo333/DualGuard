# -*- coding: utf-8 -*-
"""`/api/sessions` 的对外字段形状（2号 18:28）。

要钉住的三件事：
  ① live 与 recent 都要带 `level`（`high/grey/low/""`；空串＝还没出结论，不是 low）；
  ② `first_frame_high_ms` 不许漏给前端——**live 与 recent 都不许**（2号 12-08 口径：
     对外只认三票后的 `first_alarm_ms`）；
  ③ `counters` 五个计数在顶层，且 `no_face_upstream` 取 `recheck.no_face_2102`
     （不是 `no_face_2102_tiny`，后者是前者子集，相加会重复计数）。

不连服务、不打网络。
"""

from __future__ import annotations

import inspect
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from server.api import main as api  # noqa: E402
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


def _snap(**kw) -> dict:
    base = {
        "sid": "127.0.0.1-1-0",
        "duration_s": 30.0,
        "face_frames": 300,
        "faces_done": 300,
        "faces_no_result": 0,
        "small_face_frames": 0,
        "gen_calls": 5,
        "gen_gate_noface": 0,
        "first_alarm_ms": 6800,
        "first_frame_high_ms": 1234,     # 内部量：必须被收口掉
        "recheck": {"runs": 5, "ok": 5, "no_face_2102": 2, "no_face_2102_tiny": 1},
    }
    base.update(kw)
    return base


class FakeSession:
    def __init__(self, snap: dict):
        self._s = snap

    def summary(self) -> dict:
        return dict(self._s)


print("== summary() 里给 level 与 p ==")
src = inspect.getsource(Session.summary)
check('snap["level"]' in src, "summary() 里写了 level")
check('snap["p"]' in src, "summary() 里写了 p")
check("_last_fused" in src, "level 取自 _last_fused（融合结果，不是凭时长推）")

print("== _public_fields：去内部量、补派生 ==")
out = api._public_fields(_snap())
check("first_frame_high_ms" not in out, "收口后没有 first_frame_high_ms")
check(out.get("first_alarm_ms") == 6800, "first_alarm_ms 保留（这是对外唯一的首警口径）")
check(out.get("level") == "", "没有融合结论时 level 是空串，不是 low")
check(out.get("reason") == "ok", "reason 被补齐")
check(isinstance(out.get("counters"), dict), "counters 是对象")

print("== counters 九个计数 ==")
c = out["counters"]
check(set(c) == {"face_frames", "no_result", "too_small", "patch_noface",
                 "no_face_upstream", "silent_skips", "degraded", "upstream_timeout",
                 "audio_direct"},
      "counters 就是那九个键（12-12 拆 degraded/upstream_timeout，12-13 加 audio_direct）")
check(c["no_face_upstream"] == 2, "no_face_upstream 取 recheck.no_face_2102（不含 tiny）")
check(c["face_frames"] == 300 and c["no_result"] == 0, "计数取原值")

print("== level 值域原样透传 ==")
for lv in ("high", "grey", "low"):
    o = api._public_fields(_snap(level=lv))
    check(o["level"] == lv, f"level={lv} 原样保留")

print("== _public_session 也走同一套收口 ==")
o = api._public_session(FakeSession(_snap(level="high")))
check("first_frame_high_ms" not in o, "_public_session 去掉了 first_frame_high_ms")
check(o["level"] == "high" and o["reason"] == "ok", "_public_session 带 level/reason")
check(isinstance(o.get("counters"), dict), "_public_session 带 counters")

print("== recent 的收口点在 close 分支 ==")
close_src = inspect.getsource(api)
check("RECENT.append(_public_fields(" not in close_src, "不是靠一层 wrapper")
check("snap = _public_fields(snap)" in close_src, "close 分支先收口再 append")
check("RECENT.append(snap)" in close_src, "append 的是收口后的 dict")

print("== 收口幂等（同一份 dict 再过一次不变） ==")
once = api._public_fields(_snap(level="grey"))
twice = api._public_fields(dict(once))
check(once == twice, "重复收口结果一致（recent 二次过手不会变）")

print("== frame_misalign：框错位 vs 窗口里真没人（5号 18:44） ==")
from server.core.session_reason import is_frame_misalign  # noqa: E402

# 坐标错位：上游 2102 一片，本地判头却说补丁里有脸
check(is_frame_misalign(_snap(recheck={"invalid": 10, "no_face_2102": 9},
                              gen_gate_noface=0)) is True, "9/10 且本地有脸 -> True")
# 画面里真没人：本地判头也报无脸
check(is_frame_misalign(_snap(recheck={"invalid": 10, "no_face_2102": 9},
                              gen_gate_noface=4)) is False, "本地也报无脸 -> False（换窗口即可）")
# 超时为主：2102 不到一半
check(is_frame_misalign(_snap(recheck={"invalid": 10, "no_face_2102": 2},
                              gen_gate_noface=0)) is False, "2/10 -> False")
# 样本太少
check(is_frame_misalign(_snap(recheck={"invalid": 3, "no_face_2102": 3},
                              gen_gate_noface=0)) is False, "样本 3 票 -> False（别开场就喊）")
check(is_frame_misalign(None) is False, "非 dict 不抛")
o = api._public_fields(_snap(recheck={"invalid": 10, "no_face_2102": 9}, gen_gate_noface=0))
check(o["frame_misalign"] is True, "_public_fields 带 frame_misalign（live/recent 共用）")
check("frame_misalign" in inspect.getsource(api.stats_sessions), "/api/stats/sessions 直通")

print()
print(f"共 {_checks} 项，失败 {len(_fails)}")
if _fails:
    for f in _fails:
        print("  -", f)
    sys.exit(1)
