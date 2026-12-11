# -*- coding: utf-8 -*-
"""启动器收尾契约（2号 2026-12-11 P1-2 / P3-3）：留在后台还是跟着壳一起退。

钉两件事：

  1. `_keep_children()`：`--keep` / `--no-shell` / `--only X` 都必须留下子进程。
     以前 `--no-shell` 跑到 `finally:` 会把刚起的服务端、上游、桌宠、球全
     terminate —— 命令看着"成功"，其实什么都没留下。
  2. `size_str()`：小于 1MB 的文件按 KB 显示。227KB 的 `models\\yunet.onnx`
     以前显示成「有 0MB」，看起来像文件坏了（2号 P3-3）。

跑法：python 程序\\tools\\test_launch_keep.py
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve()
SRC = HERE.parent.parent if HERE.parent.name == "tools" else HERE.parent
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from tools import launch_all as la  # noqa: E402

fails: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    print(("  PASS  " if cond else "  FAIL  ") + name + (("   " + extra) if extra else ""))
    if not cond:
        fails.append(name)


def ns(**kw):
    base = {"keep": False, "no_shell": False, "only": None}
    base.update(kw)
    return SimpleNamespace(**base)


print("== 1. 收尾策略 ==")
check("默认起法（壳退出后收尾）→ 杀", la._keep_children(ns()) is False)
check("--keep → 留", la._keep_children(ns(keep=True)) is True)
check("--no-shell → 留（这是 P1-2 的正题）", la._keep_children(ns(no_shell=True)) is True)
check("--only server → 留", la._keep_children(ns(only="server")) is True)
check("--only shell → 也留（不杀别人）", la._keep_children(ns(only="shell")) is True)
check("--no-shell + --only pet → 留", la._keep_children(ns(no_shell=True, only="pet")) is True)
check("缺属性时不炸（老调用方）", la._keep_children(SimpleNamespace()) is False)

print("== 2. 大小显示 ==")
check("227KB → KB 级", la.size_str(227 * 1024) == "227.0KB", la.size_str(227 * 1024))
check("308KB → KB 级", la.size_str(308 * 1024) == "308.0KB")
check("12.7KB 小文件不再显示 0MB", la.size_str(13000) == "12.7KB", la.size_str(13000))
check("1.1GB → MB 级", la.size_str(int(1.1 * 1024 ** 3)) == "1126.4MB", la.size_str(int(1.1 * 1024 ** 3)))
check("恰好 1MB 走 MB 分支", la.size_str(1024 * 1024) == "1.0MB", la.size_str(1024 * 1024))

print("== 3. 源头断言（防止哪天又被写回去）==")
src = (SRC / "tools" / "launch_all.py").read_text(encoding="utf-8")
check("finally 里调用 _keep_children", "keep = _keep_children(args)" in src)
check("不再有裸的 args.keep or args.no_shell", "keep = args.keep or args.no_shell" not in src)
check("体检行改用 size_str", '有 {size_str(p.stat().st_size)}' in src)
check("没有残留的 0f}MB 硬格式", "stat().st_size / 1024 / 1024:.0f}MB" not in src)

print()
if fails:
    print(f"FAIL {len(fails)} 项：" + "; ".join(fails))
    sys.exit(1)
print("全部通过。")
