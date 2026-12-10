"""盯住悬浮球菜单 id 与宿主分支的契约。

2026-12-10 的事故：交付包 `ball_ui.BallUI._menu_entries()` 给「打开监控台」这项
的 id 是 `monitor`，而 `ball_state_host.on_action()` 只认 `open` → 点下去落到
if/elif 链外，**静默什么都不做**（主人报"桌宠点打开监控台没反应"，日志一片干净）。

这类 bug 单元测试抓不到、看代码也不显眼，只能把"菜单 id 集合"和"宿主的分支集合"
摆在一起对。本文件从 `悬浮球_定版\01_源码\ball_ui.py` 里正则抠出所有 `"id": "xxx"`，
逐个过 `_canon_action()`，断言落在宿主认识的分支里。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE.parent
ROOT = SRC.parent
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import ball_state_host as B  # noqa: E402

BALL_UI = ROOT / "悬浮球_定版" / "01_源码" / "ball_ui.py"

# on_action() 里真的有分支的 id（改这里必须同时改 on_action，反之亦然）
BRANCHES = {"toggle", "source", "open", "hide"}
# 交付包里留着的开发项：宿主不专门处理，落到末尾兜底 toast「未处理的菜单：…」
DEV_ITEMS = {"alert"}


def menu_ids() -> list[str]:
    text = BALL_UI.read_text(encoding="utf-8")
    # 只认菜单项那种 {"id": "xxx", "label": ...} 形态
    return re.findall(r'\{\s*"id":\s*"([a-z_]+)"', text)


def main() -> int:
    fails = []

    if not BALL_UI.is_file():
        print(f"[FAIL] 找不到 {BALL_UI}")
        return 1

    ids = menu_ids()
    print(f"菜单 id：{ids}")

    # 1) 别名表本身
    if B._canon_action("monitor") != "open":
        fails.append("_canon_action('monitor') 没映射到 'open'")
    if B._canon_action("open") != "open":
        fails.append("_canon_action('open') 不该被改写")
    if B._canon_action("source") != "source":
        fails.append("_canon_action('source') 不该被改写")

    # 2) 每个菜单 id 都必须落到宿主认识的分支
    for mid in ids:
        canon = B._canon_action(mid)
        if canon in BRANCHES:
            print(f"  {mid:8s} -> {canon:8s} 有分支")
        elif mid in DEV_ITEMS:
            print(f"  {mid:8s} -> {canon:8s} 开发项，走兜底 toast")
        else:
            fails.append(f"菜单项 {mid!r} 映射成 {canon!r}，宿主没有这个分支（点了会没反应）")

    # 3) 反向：宿主有分支但菜单里没有，说明菜单被改掉了
    canon_ids = {B._canon_action(i) for i in ids}
    for b in BRANCHES - canon_ids:
        fails.append(f"宿主有分支 {b!r} 但菜单里没有对应项（菜单可能被改）")

    for f in fails:
        print(f"[FAIL] {f}")
    print(f"结论：{'PASS' if not fails else 'FAIL'} / {len(ids)} 个菜单项 / {len(fails)} 条问题")
    return 0 if not fails else 1


if __name__ == "__main__":
    raise SystemExit(main())
