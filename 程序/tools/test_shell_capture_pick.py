"""壳的取流不能挑自家窗口（12-13 现场：预览挑中 `DGBall`，60×60，直接 NotReadableError）。

`界面/ui-shell/main.js` 的 `setDisplayMediaRequestHandler` 原来在标题撞不上腾讯会议时
取"第一个窗口源"，而桌面上的第一个窗口常常是**我们自己的球**或壳。
这份用例钉住三条：排除表在、排除表在 `pick` 之前生效、退路还在（不能因为过滤把 pick 弄成 undefined）。
"""
from __future__ import annotations

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[2]      # 项目根
MAIN_JS = ROOT / "界面" / "ui-shell" / "main.js"

FAILS: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"[{'OK' if ok else 'FAIL'}] {name}{('  ' + detail) if detail and not ok else ''}")
    if not ok:
        FAILS.append(name)


def main() -> int:
    check("main.js 在", MAIN_JS.is_file())
    src = MAIN_JS.read_text(encoding="utf-8", errors="replace")

    m = re.search(r"const SELF_OR_JUNK = /([^/]+)/i;", src)
    check("有 SELF_OR_JUNK 排除表", m is not None)
    pat = m.group(1) if m else ""
    for word in ("dualguard", "dgball", "program manager", "nvidia"):
        check(f"排除表含 {word}", word in pat, pat)

    i_filter = src.find("SELF_OR_JUNK")
    i_tencent = src.find("byTitle(sources, '腾讯会议')")
    i_pick_last = src.rfind("sources[0]")
    check("过滤先于挑窗口", 0 <= i_filter < i_tencent, f"{i_filter} vs {i_tencent}")
    check("仍有 sources[0] 兜底", i_pick_last > i_tencent)

    # 过滤不能把"腾讯会议"一起排掉（正则里没有会议类词）
    for bad in ("腾讯", "wemeet", "meeting"):
        check(f"排除表没有误伤 {bad}", bad not in pat, pat)

    print()
    print(f"{'PASS' if not FAILS else 'FAIL'} —— {8 - len(FAILS)}/8")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    raise SystemExit(main())
