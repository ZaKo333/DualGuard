"""启动器的 `shared/` 导入路径回归（12-13 实测踩到）。

症状：以 `python tools\\launch_all.py` 执行时 `sys.path[0]` 是 **`程序\\tools`**，
`from shared.ascii_tmp import …` 直接 ModuleNotFoundError，启动日志只剩一行

    [ascii-tmp] 无法加载 shared.ascii_tmp：No module named 'shared'

然后静默跳过 ASCII 临时目录 —— 中文用户名下 YuNet 会"一直没脸"，
而启动器看起来一切正常。修法是把 `SRC`（`程序\\`）补进 `sys.path`。

这份用例跑的是**真子进程** `--check`，因为问题只在"脚本方式执行"时才出现，
`import launch_all` 的模块方式永远看不见它（模块方式 sys.path 里本来就有 `程序\\`）。
"""
from __future__ import annotations

import pathlib
import subprocess
import sys

FAILS: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"[{'OK' if ok else 'FAIL'}] {name}{('  ' + detail) if detail and not ok else ''}")
    if not ok:
        FAILS.append(name)


def main() -> int:
    tools = pathlib.Path(__file__).resolve().parent
    src = tools.parent
    launcher = tools / "launch_all.py"
    check("launch_all.py 在", launcher.is_file())

    text = launcher.read_text(encoding="utf-8")
    check("源码里给 sys.path 补了 SRC", "for _p in (str(SRC), str(ROOT)):" in text)

    r = subprocess.run([sys.executable, str(launcher), "--check"],
                       cwd=str(src), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=120)
    out = (r.stdout or "") + (r.stderr or "")
    check("没有 ModuleNotFoundError: shared", "无法加载 shared.ascii_tmp" not in out,
          out.strip().splitlines()[-1] if out.strip() else "(无输出)")
    line = next((ln for ln in out.splitlines() if "ASCII 临时目录" in ln), "")
    check("--check 打出了 ASCII 临时目录一行", bool(line), line)
    check("该行不是「探测失败」", "探测失败" not in line, line)
    # 打包版 exe 由 2号 验；源码树这里只保证"导入通了、后面照常跑"
    check("--check 退出码 0", r.returncode == 0, f"exit={r.returncode}")

    print()
    print(f"{'PASS' if not FAILS else 'FAIL'} —— {6 - len(FAILS)}/6")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    raise SystemExit(main())
