# -*- coding: utf-8 -*-
"""`install_env.py::check_secrets_values()` 的回归：change-me 必须判 FAIL。

为什么单独测：这条检查只在你把包发给别人时才有用（本机 secrets.bat 早填好了），
所以真机上永远走不到 FAIL 分支——不测就等于没写。测法是把 `install_env.SRC`
指到临时目录，塞一份带占位值的 secrets.bat。
"""
from __future__ import annotations

import io
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]          # 素材与源码
REPO = ROOT.parent                                  # 仓库根（install_env.py 在这里）
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(ROOT))

import install_env  # noqa: E402

ok = bad = 0


def check(cond: bool, name: str, extra: str = "") -> None:
    global ok, bad
    if cond:
        ok += 1
        print(f"  [ok] {name}")
    else:
        bad += 1
        print(f"  [xx] {name}  {extra}")


def run(dirpath: Path) -> tuple[bool, str]:
    old = install_env.SRC
    install_env.SRC = dirpath
    buf = io.StringIO()
    try:
        with redirect_stdout(buf):
            res = install_env.check_secrets_values()
    finally:
        install_env.SRC = old
    return res, buf.getvalue()


tmp = Path(tempfile.mkdtemp())

# 1) 根本没有 secrets.bat → FAIL
res, out = run(tmp)
check(res is False and "不存在" in out, "缺 secrets.bat → FAIL", out.strip()[:80])

# 2) 模板占位值 → FAIL，且要说出是哪几个变量
(tmp / "secrets.bat").write_text(
    'set "SHENYING_TOKEN=change-me"\n'
    'set "SHENYING_RECHECK_KEY=CHANGE-ME"\n'
    'set "SHENYING_LLM_API_KEY=sk-real-looking"\n',
    encoding="utf-8")
res, out = run(tmp)
check(res is False, "有 change-me → FAIL", out.strip()[:80])
check("SHENYING_TOKEN" in out and "SHENYING_RECHECK_KEY" in out,
      "报告里点名了哪两个变量", out.strip()[:120])
check("SHENYING_LLM_API_KEY" not in out.split("占位值")[-1][:60],
      "已填的变量不误报", out.strip()[:120])

# 3) 全填了 → OK（大小写混写的 change-me 也算占位）
(tmp / "secrets.bat").write_text(
    'set "SHENYING_TOKEN=dev-token"\n'
    'set "SHENYING_RECHECK_KEY=abc123"\n'
    "set SHENYING_LLM_MODEL=deepseek-chat\n",
    encoding="utf-8")
res, out = run(tmp)
check(res is True and "已填" in out, "全填 → OK", out.strip()[:80])

# 4) 空值也算没填（`set "X="` 这种半成品）
(tmp / "secrets.bat").write_text('set "SHENYING_TOKEN="\n', encoding="utf-8")
res, out = run(tmp)
check(res is False and "SHENYING_TOKEN" in out, "空值 → FAIL 并点名", out.strip()[:80])

# 5) 注释行不该被当成变量
(tmp / "secrets.bat").write_text(
    'rem set "SHENYING_TOKEN=change-me"\n'
    'set "SHENYING_TOKEN=real"\n',
    encoding="utf-8")
res, out = run(tmp)
check(res is True, "注释里的 change-me 不算（rem 行跳过）", out.strip()[:100])

print(f"\n{ok} 通过 / {bad} 失败   临时目录 {tmp}")
sys.exit(0 if bad == 0 else 1)
