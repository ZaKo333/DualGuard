"""`_text_of` 的回归：把 http_ok() 返回的 `200 b'...'` 去掉 bytes repr 壳再打印。

2号 2026-12-12 19:42 派 4号：test_ascii_tmp.py 落地后「顺带覆盖 _text_of 四例」
（第六轮 19:35 分工）。`_text_of` 在 `tools/launch_all.py`，四例 2号 已单独验过，
这里钉成回归——将来谁把剥壳逻辑改坏，run_tests 直接红。

四例（2号 19:42 原话）：`200 b'…'` / `200 []` / `200 {...}` / `404`。

跑法：``python tools\\test_text_of.py``
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # 程序\
# launch_all 在 tools/ 目录、不是包，直接把这个目录塞进 sys.path 再 import
sys.path.insert(0, str(ROOT / "tools"))

from launch_all import _text_of  # noqa: E402

FAILED: list[str] = []
TOTAL = 0


def check(ok: bool, name: str, detail: str = "") -> None:
    global TOTAL
    TOTAL += 1
    if ok:
        print("PASS " + name)
    else:
        print("FAIL " + name + (f"  [{detail}]" if detail else ""))
        FAILED.append(name)


def _eq(msg, want: str, name: str) -> None:
    got = _text_of(msg)
    check(got == want, name, f"got={got!r} want={want!r}")


# --- 1. 四例（2号 19:42 口径） ---
# 200 b'…'：剥掉 `b'` 壳，body 末尾的 `'` 一起去掉
_eq('200 b\'{"ok":true}\'', '200 {"ok":true}', "200 b'…' 剥壳")
# 200 []：没有 b 壳，原样
_eq("200 []", "200 []", "200 [] 无壳原样")
# 200 {...}：没有 b 壳（dict 的 str），原样
_eq('200 {"code":0}', '200 {"code":0}', "200 {...} 无壳原样")
# 404：只有状态码（http_ok 的 HTTPError 分支是 "HTTP 404"）
_eq("HTTP 404", "HTTP 404", "404 无 body 原样")

# --- 2. 边界：双引号 body、bytes 输入、超长截断、异常兜底 ---
_eq('200 b"{\\"a\\":1}"', '200 {"a":1}', "b\" 双引号壳也剥")
_eq(b'200 b\'{"x":1}\'', '200 {"x":1}', "bytes 输入也能剥壳")
long_body = "x" * 300
out = _text_of(f"200 b'{long_body}'")
check(len(out) <= 161 and out.endswith("\u2026"), "超长截断到 limit（含省略号）", f"len={len(out)}")
check(_text_of(None) == "None", "None 不抛（异常兜底 str(msg)）", repr(_text_of(None)))

print(f"\n{'FAILED: ' + ', '.join(FAILED) if FAILED else 'ALL PASS'}  {TOTAL - len(FAILED)}/{TOTAL}")
sys.exit(1 if FAILED else 0)
