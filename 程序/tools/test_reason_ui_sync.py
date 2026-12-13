"""`reason` 枚举 ↔ 页面文案的对齐回归（2号 2026-12-12 19:42 派 4号）。

后端 `session_reason.REASONS` 里每个「没结论」的枚举，前端 `monitor-core.js` 的
`insufficientReason()` 都要有对应文案；否则用户看到 `reason=degraded` 却显示空白
或兜底，等于「证据不足」的原因被吞掉。

重点钉住 2号 19:15 拆出来的三条新枚举：`degraded` / `no_face` / `upstream_timeout`。
这三条的文案是 1号 19:30 定的口径，5号 落在 `monitor-core.js` 的 `map` 对象里。

跑法：``python tools\\test_reason_ui_sync.py``
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # 程序\
sys.path.insert(0, str(ROOT))

from server.core.session_reason import REASONS  # noqa: E402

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


# 前端源文件（壳镜像 copy-web 由它生成；只认这一个源，别读 ui-shell 的镜像，
# 否则镜像没重打时这里会读到旧文案、误报「前端没跟上」）。
JS = ROOT.parent / "界面" / "web" / "monitor-core.js"


def _js_text() -> str:
    if not JS.is_file():
        return ""
    return JS.read_text(encoding="utf-8")


def _literal(js: str, key: str) -> str | None:
    """提取 `key: '字面量文案'` 里的字面量；`no_result: noResultText` 这种表达式返回 None。"""
    m = re.search(rf"\b{re.escape(key)}\s*:\s*'([^']*)'", js)
    return m.group(1) if m else None


def _has_key(js: str, key: str) -> bool:
    """宽松：`key:` 出现即可（覆盖表达式值的条目，如 no_result）。"""
    return re.search(rf"\b{re.escape(key)}\s*:", js) is not None


js = _js_text()
check(bool(js), f"能读到 {JS.name}", f"{JS}" if not js else f"{len(js)} 字节")

# --- 1. 后端 REASONS 的契约（新枚举必须在集合里，旧值不再产出） ---
check({"no_face", "degraded", "upstream_timeout"} <= set(REASONS),
      "REASONS 含拆出来的 no_face / degraded / upstream_timeout")
check("patch_no_face" not in REASONS,
      "REASONS 不再产出旧值 patch_no_face（页面按 no_face 认）")

# --- 2. 三条新枚举：前端必须有非空字面量文案（1号 19:30 口径） ---
for key, needle in (
    ("degraded", "磨"),
    ("no_face", "脸"),
    ("upstream_timeout", "超时"),
):
    lit = _literal(js, key)
    check(lit is not None and lit.strip() != "", f"前端 map 有 {key} 非空文案",
          f"lit={lit!r}" if (lit is None or not lit.strip()) else f"lit={lit!r}")
    if lit:
        check(needle in lit, f"{key} 文案含关键词「{needle}」", lit)

# --- 3. 后端其余「没结论」枚举，前端都要有对应条目（ok 是有结论，不需要文案） ---
NEEDS_UI = [r for r in REASONS if r != "ok"]
for r in NEEDS_UI:
    check(_has_key(js, r), f"前端 map 有 {r} 条目", f"{r} 缺文案条目")

# --- 4. 前端 map 里的 reason 键不得多出后端不认识的新枚举（避免两端各说各的） ---
#     前端 map 里允许出现、但**不是后端 reason 枚举**的键（兼容别名 / 前端自有 UI 态）。
#     加新键：在下面 dict 加一行，并在注释写清它属于哪一类，否则本测试会红——
#     这是故意的，逼两端同步，不是静默漂移。
ALLOWED_EXTRA = {
    "patch_no_face":       "旧值兼容别名：服务端已改产 no_face，老账本回看要能读",
    "no_usable_score":     "前端自有 UI 态：复核还没攒出可用分（非后端 reason）",
    "recheck_unavailable": "前端自有 UI 态：复核器不可达（非后端 reason）",
}
# 从 map 对象那一段（no_frames: 到 recheck_unavailable:）提取键名，别扫全文件
seg = js[js.find("const map = {"): js.find("};", js.find("const map = {")) + 2]
keys_in_map = set(re.findall(r"\b([a-z_]+)\s*:", seg))
unknown = keys_in_map - set(REASONS) - set(ALLOWED_EXTRA)
check(not unknown, f"前端 map 没有后端不认识的 reason 键", f"unknown={sorted(unknown)}")

print(f"\n{'FAILED: ' + ', '.join(FAILED) if FAILED else 'ALL PASS'}  {TOTAL - len(FAILED)}/{TOTAL}")
sys.exit(1 if FAILED else 0)
