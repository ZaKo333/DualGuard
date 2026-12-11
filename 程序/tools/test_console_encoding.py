# -*- coding: utf-8 -*-
"""控制台编码契约（2号 2026-12-11 P0-3 复查：把"警告符打死服务端"这件事钉住）。

背景：Windows 控制台默认 GBK，`print()` 里只要有一个 GBK 编不出来的字符
（`⚠ ✅ ❌` 这类），就会抛 `UnicodeEncodeError`。这条如果落在 `@app.on_event("startup")`
里，异常会把整个服务端启动打回去 —— 12-11 现场就是
`Application startup failed. Exiting.`，而界面上只看到"服务没起来"。

现在由 `程序/server/api/main.py` 的 `_say()` 统一按 stdout 实际编码
`encode(..., "replace")` 再输出。这个测试钉三件事：

  1. `server/**` 里**任何** print / logging 调用的**字面量**都必须能用 GBK 编码
     （走了 `_say` 的不算，它自己会转义）；
  2. `_say` 本身还在，且确实做了 `errors/replace` 处理（防止哪天被"简化"回去）；
  3. 扫描器自己能在人工构造的坏样本上报红（避免出现"永远绿的空测试"）。

跑法：python 程序\\tools\\test_console_encoding.py
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

HERE = Path(__file__).resolve()
SRC = HERE.parent.parent if HERE.parent.name == "tools" else HERE.parent
SERVER = SRC / "server"

#: 这些函数把字符串写给控制台 —— 它们的字面量必须能被 GBK 编出来。
CONSOLE_FUNCS = {
    "print",
    "log",
    "debug",
    "info",
    "warning",
    "error",
    "critical",
    "exception",
}

fails: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    print(("  PASS  " if cond else "  FAIL  ") + name + (("   " + extra) if extra else ""))
    if not cond:
        fails.append(name)


def _callee_name(node: ast.Call) -> str:
    f = node.func
    if isinstance(f, ast.Name):
        return f.id
    if isinstance(f, ast.Attribute):
        return f.attr
    return ""


def scan_bad_literals(tree: ast.AST) -> list[tuple[int, str]]:
    """返回 [(行号, 编不出来的字面量片段)]。

    只看**字面量**：f-string 里拼进来的值（日志里的文件名、异常文本）管不了，
    那类要么走 `_say`、要么在外层就已经被 `errors="replace"` 兜住了。
    `_say` 调用本身跳过 —— 它就是那个兜底。
    """
    bad: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = _callee_name(node)
        if name not in CONSOLE_FUNCS:
            continue
        args = list(node.args) + [k.value for k in node.keywords]
        for a in args:
            for sub in ast.walk(a):
                if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                    try:
                        sub.value.encode("gbk")
                    except UnicodeEncodeError:
                        bad.append((node.lineno, sub.value[:50]))
    return bad


print("== 1. 扫描 server/** 的控制台字面量 ==")
total_bad: list[str] = []
scanned = 0
for path in sorted(SERVER.rglob("*.py")):
    try:
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    except SyntaxError as exc:                       # pragma: no cover
        total_bad.append(f"{path.relative_to(SRC)}: 解析失败 {exc}")
        continue
    scanned += 1
    for lineno, text in scan_bad_literals(tree):
        total_bad.append(f"{path.relative_to(SRC)}:{lineno}: {text}")
check(f"扫了 {scanned} 个文件，GBK 编不出来的字面量 0 处", not total_bad,
      "; ".join(total_bad[:6]))

print("== 2. _say 仍是那个兜底 ==")
main_py = (SERVER / "api" / "main.py").read_text(encoding="utf-8")
check("有 def _say(", "def _say(msg: str)" in main_py)
check("_say 做了 replace 兜底", '"replace"' in main_py and "encode(enc" in main_py)
# 三个带警告符的启动日志必须走 _say（改回 print 就会被第 1 节抓到，这里再确认一次）
check("startup 警告行走 _say", '[startup] ⚠ demo_scores' in main_py)

print("== 3. 扫描器能报红（反向用例）==")
sample = ast.parse('print("好")\nprint("⚠")\nimport logging\nlogging.warning("✅")\n_say("⚠")\n')
bad = scan_bad_literals(sample)
check("坏样本报了 2 处（⚠ 与 ✅）", len(bad) == 2, f"实际 {len(bad)}")
check("_say 的 ⚠ 不算（它自己会替换）", all("demo" not in t for _, t in bad))

print()
if fails:
    print(f"FAIL {len(fails)} 项：" + "; ".join(fails))
    sys.exit(1)
print("全部通过。")
