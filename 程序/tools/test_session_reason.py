"""`reason` / `counters` 的回归：两处消费者必须给同一个值（2026-12-09 17:45）。

钉住四件事：
1. 七个分支的判定顺序（`patch_no_face` 必须排在 `no_result` 之前，否则"补丁里没脸"
   永远被上游 2102 抢走，现场看到的还是那句"引擎没给结论"）。
2. 三个比例判据都要**分母**：`patch_no_face` 要 `gen_calls>=3`、`recheck_failed` 要
   `runs>=3`，边界 0.5 不算命中（用 `>` 不是 `>=`）。
3. `counters` 的形状固定（2号 17:15 给的四个键），缺字段不抛。
4. `/api/sessions` 的 `_session_reason` 与 `/ws/view` 的 `fused.reason` 走同一个函数：
   `main._session_reason` 是委托、`Session._fused_snapshot` 里确实注入了这两个键。

跑法：python tools\\test_session_reason.py
"""

from __future__ import annotations

import inspect
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server.core.session_reason import REASONS, counters_of, reason_of  # noqa: E402

FAILED: list[str] = []
TOTAL = 0


def check(ok: bool, name: str, detail: str = "") -> None:
    global TOTAL
    TOTAL += 1
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""))
    if not ok:
        FAILED.append(name)


# --- 1. 七个分支 ---
CASES = [
    ("no_frames", {}),
    ("no_frames", {"face_frames": 0, "faces_done": 0}),
    ("face_too_small", {"face_frames": 53, "small_face_frames": 30}),
    ("no_face", {"face_frames": 100, "faces_done": 100, "faces_no_result": 53,
                  "gen_calls": 6, "gen_gate_noface": 5}),
    # 2026-12-12 19:15（2号 第六轮）：上游给过票（ok>=3）、画面重度磨皮、还没出结论
    # => degraded，而不是"补丁没脸"（那条会让人去摆正脸，怎么摆都没用）
    ("degraded", {"face_frames": 192, "faces_done": 186, "faces_no_result": 6,
                   "heavy_ratio": 0.958, "level": "",
                   "gen_calls": 4, "gen_gate_noface": 1,
                   "recheck": {"runs": 5, "ok": 5, "invalid": 0}}),
    # 无效票里超时占多数 => upstream_timeout
    ("upstream_timeout", {"face_frames": 120, "faces_done": 40, "faces_no_result": 12,
                           "recheck": {"runs": 6, "ok": 3, "invalid": 3,
                                        "upstream_timeout": 3, "no_face_2102": 0}}),
    ("no_result", {"face_frames": 100, "faces_done": 100, "faces_no_result": 53}),
    ("too_few_frames", {"face_frames": 100, "faces_done": 1}),
    ("recheck_failed", {"face_frames": 100, "faces_done": 10, "faces_no_result": 0,
                        "recheck": {"runs": 5, "ok": 0}}),
    ("ok", {"face_frames": 100, "faces_done": 10, "faces_no_result": 0,
            "recheck": {"runs": 5, "ok": 4}}),
    ("ok", {"face_frames": 134, "small_face_frames": 0, "faces_done": 134,
            "faces_no_result": 0, "gen_calls": 3, "gen_gate_noface": 0,
            "recheck": {"runs": 25, "ok": 25}}),
]
for want, snap in CASES:
    got = reason_of(snap)
    check(got == want, f"reason={want}", f"got={got} snap={snap}")

# --- 2. 分母与边界 ---
check(reason_of({"face_frames": 100, "faces_done": 10, "faces_no_result": 9,
                 "gen_calls": 2, "gen_gate_noface": 2}) == "no_result",
      "no_face 需要至少 3 次调用（2 次不算）")
check(reason_of({"face_frames": 100, "faces_done": 10, "faces_no_result": 0,
                 "gen_calls": 4, "gen_gate_noface": 2}) == "ok",
      "no_face 占比正好 0.5 不算命中")
check(reason_of({"face_frames": 100, "small_face_frames": 50}) != "face_too_small",
      "face_too_small 占比正好 0.5 不算命中")
check(reason_of({"face_frames": 100, "faces_done": 10, "faces_no_result": 0,
                 "recheck": {"runs": 2, "ok": 0}}) == "ok",
      "recheck_failed 需要 runs>=3")
check(reason_of({"face_frames": "53", "small_face_frames": None}) == "ok"
      or reason_of({"face_frames": "53", "small_face_frames": None}) == "too_few_frames",
      "字符串/None 字段不抛（fail-soft）")
check(reason_of(None) == "no_frames", "非 dict 输入回 no_frames")
check(reason_of({"face_frames": 10, "small_face_frames": 6,
                 "gen_calls": 9, "gen_gate_noface": 9}) == "face_too_small",
      "人脸过小排在补丁无脸之前")

# --- 3. counters（六个键：no_face_upstream 是 4号 17:34 按 2号 18:05 契约补的，
#        silent_skips 是 12-10 按 2号 19:33「每会话一个 AudioRechecker」补的）---
c = counters_of({"face_frames": 53, "faces_no_result": 53,
                 "small_face_frames": 0, "gen_gate_noface": 5,
                 "audio_recheck": {"silent_skips": 4, "direct_runs": 7},
                 "recheck": {"runs": 6, "ok": 4, "invalid": 2, "no_face_2102": 2}})
check(c == {"face_frames": 53, "no_result": 53, "too_small": 0, "patch_noface": 5,
            "no_face_upstream": 2, "silent_skips": 4,
            "degraded": 0, "upstream_timeout": 0, "audio_direct": 7},
      "counters 九个键", str(c))
check(counters_of(None) == {"face_frames": 0, "no_result": 0, "too_small": 0,
                            "patch_noface": 0, "no_face_upstream": 0,
                            "silent_skips": 0, "degraded": 0,
                            "upstream_timeout": 0, "audio_direct": 0},
      "counters 对 None 不抛")
check(counters_of({"audio_recheck": {"silent_skips": 3}})["silent_skips"] == 3,
      "audio_recheck.silent_skips 透出（页面能看见「静音被跳过」）")
check(counters_of({"recheck": {"runs": 1}})["no_face_upstream"] == 0,
      "recheck 里没有 no_face_2102 时记 0（老快照/上游没给）")
check(counters_of({"recheck": "坏数据"})["no_face_upstream"] == 0,
      "recheck 不是 dict 也不抛")
check(len(REASONS) == 9 and {"no_face", "degraded", "upstream_timeout"} <= set(REASONS),
      "REASONS 九个值，含拆出来的 no_face / degraded / upstream_timeout")
check("patch_no_face" not in REASONS, "旧值 patch_no_face 不再产出（页面按 no_face 认）")

# 复核器的 2102 计数：判据必须和 recheck_dump.is_face_miss 同源
from server.core.recheck import RecheckStats  # noqa: E402
from server.core.recheck_dump import is_face_miss  # noqa: E402


class _Outcome:
    def __init__(self, note: str) -> None:
        self.note = note


check(is_face_miss(_Outcome("上游 2102 未检测到人脸")) and
      is_face_miss(_Outcome("code=2102 msg=未检测到人脸")) and
      not is_face_miss(_Outcome("上游 401 鉴权失败")) and
      not is_face_miss(_Outcome("上游 500 内部错误")),
      "is_face_miss 只认 2102/未检测到人脸，不认 401/500")
rs = RecheckStats()
check(rs.snapshot().get("no_face_2102") == 0, "RecheckStats 默认 0 且 snapshot 透出")
rs.no_face_2102 += 3
check(rs.snapshot()["no_face_2102"] == 3, "RecheckStats 计数进 snapshot")

# --- 4. 两个消费者共用一套判据 ---
from server.core.session import Session  # noqa: E402  （import 较重，放在最后）
from server.core.session import SessionStats  # noqa: E402
from server.api.main import _session_reason  # noqa: E402

snap = {"face_frames": 100, "faces_done": 10, "faces_no_result": 0,
        "recheck": {"runs": 5, "ok": 4}}
check(_session_reason(snap) == reason_of(snap), "/api/sessions 的 reason 与 reason_of 同源")

src = inspect.getsource(Session._fused_snapshot)
check('out["reason"]' in src and "reason_of(" in src, "fused 注入 reason")
check('out["counters"] = counters_of(' in src, "fused 注入 counters")

st = SessionStats()
check(getattr(st, "gen_calls", None) == 0, "Stats.gen_calls 默认 0")
st.gen_calls += 2
check(st.snapshot().get("gen_calls") == 2, "snapshot 透出 gen_calls")

# --- 5. reason 要能活过会话结束（账本 + 历史接口） ---
sum_src = inspect.getsource(Session.summary)
check('snap["reason"] = reason_of(snap)' in sum_src, "summary() 里算 reason（账本也能拿到）")

import server.api.main as _m  # noqa: E402

led_src = inspect.getsource(_m._record_session_close)
check('"reason": snap.get("reason")' in led_src, "账本写入 reason")
check('"gen_calls": int(snap.get("gen_calls") or 0)' in led_src, "账本写入 gen_calls")
check('"no_face_upstream": int((snap.get("recheck") or {}).get("no_face_2102") or 0)'
      in led_src, "账本写入 no_face_upstream（4号 要的第五个计数）")
check('"counters": counters_of(snap)' not in led_src,
      "账本不套 counters 对象（2号 18:02 决定：平铺，便于按列过滤）")
check('"faces_no_result": int(snap.get("faces_no_result") or 0)' in led_src,
      "账本写入 faces_no_result（平铺补缺）")
check('"small_face_frames": int(snap.get("small_face_frames") or 0)' in led_src,
      "账本写入 small_face_frames（平铺补缺）")
check('"no_face_upstream_tiny": int((snap.get("recheck") or {}).get("no_face_2102_tiny") or 0)'
      in led_src, "账本写入 no_face_upstream_tiny（2号 18:02 归因分叉）")
hist_src = inspect.getsource(_m.stats_sessions)
check('"reason": r.get("reason")' in hist_src, "/api/stats/sessions 透传 reason")
# 2026-12-09 18:45：收口从 `_public_session` 提到 `_public_fields`（live 与 recent 共用），
# 这里跟着看新位置；行为断言在 `tools/test_sessions_level.py`。
pub_src = inspect.getsource(_m._public_fields)
check('snap["counters"] = counters_of(' in pub_src,
      "/api/sessions 顶层也给 counters（HTTP 验收不用抓 WS）")
check('"no_face_upstream": r.get("no_face_upstream")' in hist_src,
      "/api/stats/sessions 透传 no_face_upstream")
check('"counters": r.get("counters")' not in hist_src,
      "/api/stats/sessions 不透传 counters（与账本形状一致）")
check('"faces_no_result": r.get("faces_no_result")' in hist_src,
      "/api/stats/sessions 透传 faces_no_result")
check('"small_face_frames": r.get("small_face_frames")' in hist_src,
      "/api/stats/sessions 透传 small_face_frames")
check('"no_face_upstream_tiny": r.get("no_face_upstream_tiny")' in hist_src,
      "/api/stats/sessions 透传 no_face_upstream_tiny")

# 闸门文案必须带量纲（3号 12-10：lap_var 量在**原生补丁**上、`spsl.evidence` 口径，
# 缩到 224 之后**低约 22%**，即 `120`(原生) ≈ `94`(224)；不带量纲，别人拿别的口径的
# 数去比 120 就会得出"闸门坏了"的错结论）。
gen_src = inspect.getsource(Session)
check('lap_var(native)=' in gen_src, "闸门文案带 lap_var(native) 量纲")
check('patch_px(native)=' in gen_src, "闸门文案带 patch_px(native) 量纲")
check('lap_var(native)>=' in gen_src, "[startup] 那行也标了 lap_var(native)")

# 2026-12-12 20:30：`reason` 必须在 `level`/`p` 之后算。彩排现场撞到 live 行
# `reason=degraded` 而 `level=high` —— 两栏自相矛盾，根因是 summary() 里 reason 先算、
# level 后写，`degraded` 的判据读不到 level 就把"已出结论"的场次报成"画面被磨平了"。
_sum_src = inspect.getsource(Session.summary)
_i_level = _sum_src.find('snap["level"] =')
_i_reason = _sum_src.find('snap["reason"] = reason_of(snap)')
check(_i_level != -1 and _i_reason != -1 and _i_level < _i_reason,
      "summary() 先写 level/p 再算 reason（否则 high 会配 degraded）")

_hi = {"face_frames": 200, "faces_done": 200, "faces_no_result": 6, "small_face_frames": 0,
       "heavy_ratio": 0.97, "degraded_ratio": 1.0, "level": "high", "p": 0.68,
       "gen_calls": 10, "gen_gate_noface": 0,
       "recheck": {"runs": 6, "ok": 6, "invalid": 0, "dropped": 0, "no_face_2102": 0,
                   "no_face_2102_tiny": 0, "degraded_rounds": 6, "upstream_timeout": 0}}
check(reason_of(_hi) == "ok", f"已出结论(high)且画面重磨皮时 reason 应为 ok，实际 {reason_of(_hi)!r}")
_grey = dict(_hi, level="grey", p=None)
check(reason_of(_grey) == "degraded",
      f"同样画面但还在灰区时应为 degraded，实际 {reason_of(_grey)!r}")

print(f"\n{'FAILED: ' + ', '.join(FAILED) if FAILED else 'ALL PASS'}  {TOTAL - len(FAILED)}/{TOTAL}")
sys.exit(1 if FAILED else 0)
