"""SKIP_RE 自测：钉死 run_tests.py 识别「跳过」的几种写法。

背景：2026-12-11 之前 SKIP_RE 只在行首认 `SKIP`，`[SKIP]`（test_facecrop 用的
写法）匹配不上，缺夹具的用例被 run_tests 当"绿"（P2-2）。这里把四种合法写法
和反例都钉住，以后改正则跑一遍这个脚本就能回归。
"""
from __future__ import annotations

import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
import run_tests  # noqa: E402

SKIP_RE = run_tests.SKIP_RE
MISSING_FIXTURE_RE = run_tests.MISSING_FIXTURE_RE

# (输入, 应匹配?, 期望原因, 应判缺夹具?)
cases = [
    ("SKIP  当前上游（v2.1 原版）没有去闪光补丁，本用例不适用", True, "当前上游（v2.1 原版）没有去闪光补丁，本用例不适用", False),
    ("[SKIP] 缺夹具 C:\\x\\face_ref.png", True, "缺夹具 C:\\x\\face_ref.png", True),
    ("  SKIP  列不出窗口：nope", True, "列不出窗口：nope", False),
    ("[SKIP]夹具读不出", True, "夹具读不出", True),
    ("SKIP 服务端 8000 没在跑（或没响应），跳过本用例", True, "服务端 8000 没在跑（或没响应），跳过本用例", False),
    ("[FAIL] 某断言挂了", False, None, False),
    ("SKIPPY 不是跳过", False, None, False),
    ("  [PASS] 12/12", False, None, False),
    ("缺夹具但不带 SKIP 前缀，不算跳过", False, None, False),
]

fails = 0
for text, should_match, expected, should_fixture in cases:
    m = SKIP_RE.search(text)
    got = m.group(1).strip() if m else None
    matched_ok = (m is not None) == should_match
    reason_ok = (not should_match) or got == expected
    fixture_ok = (not should_match) or (bool(MISSING_FIXTURE_RE.search(got)) == should_fixture)
    ok = matched_ok and reason_ok and fixture_ok
    if not ok:
        fails += 1
        print(f"[FAIL] {text!r} -> match={m is not None} reason={got!r} "
              f"fixture={bool(got and MISSING_FIXTURE_RE.search(got))}")
    else:
        print(f"  [ok] {text!r} -> match={m is not None}"
              + (f" reason={got!r} fixture={should_fixture}" if m else ""))

if fails:
    raise SystemExit(f"{fails} 条 SKIP_RE 自测失败")
print(f"PASS {len(cases)} / {len(cases)}")
