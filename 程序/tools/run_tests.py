"""统一测试入口：跑 `tools/test_*.py`，输出一张汇总表。

为什么需要：19 个契约脚本全靠人记，改一处代码不知道要跑哪几个，结果就是"只跑
刚改的那个"——这次眨眼改完漏跑 `test_static_verdict` 才发现契约变了。这里把
"有哪些、过没过、跑了多久、失败在哪行"一次说清。

每个脚本都有**独立的超时上限**（默认 120s，`--timeout` 可改）。为什么要它：
2026-12-03 打包 exe 与上游推理同时跑时，某个脚本卡在等一个永远不来的回调上，
`run_tests` 就跟着一起卡死，看上去像"整个测试套件挂了"，实际只有一条有问题。
超时不是放宽断言，是**把"卡住"和"失败"分开报告**，并且把它的子进程一起杀掉
（`subprocess.run(timeout=)` 只杀直接子进程，孙进程会活下来继续占端口）。

用法：
    python tools\\run_tests.py            # 全跑
    python tools\\run_tests.py blink roi  # 只跑名字里含这些词的
    python tools\\run_tests.py --list     # 只列不跑
    python tools\\run_tests.py --timeout 300   # 放宽单测上限

退出码：全绿 0，有红 1（可以直接接进 CI / pre-commit）。
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
PY = sys.executable
# 单测上限：现在最慢的是 test_recheck ≈ 2.9s，120s 等于 40 倍余量。
# 定这么宽是为了**只抓"卡死"**，不去抓"慢"——慢是性能问题，不该变成红。
DEFAULT_TIMEOUT_S = 120

# 已知会红、且原因已记录的脚本：不算失败，但要显眼地挂在最后一行。
# 2026-12-01 起为空——`test_liveness_flow` 已按"动作数由 ACTIONS_PER_CHALLENGE 决定"
# 的口径改过（活体不在产品链路，测试只保证服务还能跑），现在 20/20 全绿。
# 若以后又出现"确实是已知问题"的红，把条目加回来并写清原因，别直接放宽断言。
KNOWN_RED: dict[str, str] = {}

# 「跳过」约定：脚本自己判断"当前环境不适用"时打印一行 `SKIP <原因>` 或
# `[SKIP] <原因>` 并退出 0。以前这种脚本会被算成"绿"——看上去全绿，其实有一条
# 根本没跑（test_liveness_flow 就是这样跟着 v2.0 一起退场的）。现在单列，
# 绿/跳过/红三栏分开。`[SKIP]` 带方括号的写法是 test_facecrop 用的，旧正则
# 只在行首认 `SKIP`，`[SKIP]` 匹配不上，缺夹具的用例被当绿（P2-2）。
SKIP_RE = re.compile(r"^\s*\[?\s*SKIP\b\s*\]?[\s:：]*(.*)$", re.M)

# 缺夹具不是"环境不适用"，是打包/部署问题，要单独报、退出码非 0（P0-4）。
# 匹配跳过原因里的"夹具 / fixture / face_ref / speech_*_16k"等字样。
MISSING_FIXTURE_RE = re.compile(r"夹具|fixture|face_ref|speech_\w*16k", re.IGNORECASE)


def discover(filters: list[str]) -> list[Path]:
    files = sorted(TOOLS.glob("test_*.py"))
    if filters:
        files = [f for f in files if any(k.lower() in f.stem.lower() for k in filters)]
    return files


def parse_summary(out: str) -> tuple[int | None, int | None]:
    """从输出里抓 `PASS 12 / 14` 或 `12/14 PASS` 两种写法。"""
    m = re.search(r"PASS\s+(\d+)\s*/\s*(\d+)", out)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = re.search(r"(\d+)\s*/\s*(\d+)\s*PASS", out)
    if m:
        return int(m.group(1)), int(m.group(2))
    return None, None


def _kill_tree(pid: int) -> None:
    """连孙进程一起杀。`subprocess.run(timeout=)` 只杀直接子进程，
    测试脚本起的服务/线程会活下来继续占端口，下一个用例就莫名失败。"""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                           capture_output=True, timeout=15)
        else:                                            # pragma: no cover
            os.killpg(os.getpgid(pid), 9)
    except Exception:                                     # noqa: BLE001
        pass


def run_one(path: Path, timeout_s: float = DEFAULT_TIMEOUT_S) -> dict:
    t0 = time.perf_counter()
    kwargs: dict = {}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:                                                 # pragma: no cover
        kwargs["start_new_session"] = True

    # 子进程用 GBK 写中文 stdout 时，父进程按 utf-8+replace 解码会得到 \ufffd，
    # 再往 GBK 控制台打印就 UnicodeEncodeError。这里照 svc_launch/svc_host 的约定
    # 强制子进程走 UTF-8，两边编码对齐，跳过原因里的中文才能原样回来。
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    cp = subprocess.Popen([PY, str(path)], cwd=str(ROOT),
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, encoding="utf-8", errors="replace",
                          env=env, **kwargs)
    timed_out = False
    try:
        out, _ = cp.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_tree(cp.pid)
        try:
            out, _ = cp.communicate(timeout=10)
        except Exception:                                 # noqa: BLE001
            out = ""
    dt = (time.perf_counter() - t0) * 1000
    out = out or ""

    if timed_out:
        return {"name": path.stem, "ok": False, "timeout": True,
                "note": f"超时 >{timeout_s:g}s", "ms": dt, "tail": ""}

    ok_n, total = parse_summary(out)
    ok = cp.returncode == 0 and (ok_n is None or ok_n == total)
    tail = "\n".join([ln for ln in out.strip().splitlines()
                      if ("FAIL" in ln or "Traceback" in ln or "Error" in ln)][:6])

    # 只有"本身通过"的脚本才谈得上跳过；失败的脚本里出现 SKIP 字样不算
    skip_reason = ""
    missing_fixture = False
    if ok:
        m = SKIP_RE.search(out)
        if m:
            skip_reason = (m.group(1) or "").strip()
            missing_fixture = bool(MISSING_FIXTURE_RE.search(skip_reason))

    return {"name": path.stem, "ok": ok, "timeout": False, "skip": bool(skip_reason),
            "skip_reason": skip_reason, "missing_fixture": missing_fixture,
            "note": "" if total is None else f"{ok_n}/{total}",
            "ms": dt, "tail": tail, "code": cp.returncode}


def _configure_stdout() -> None:
    """按控制台实际码页转码，避免 GBK 控制台打不出中文（与 check_env.py 同款）。

    不看 isatty：被 cmd/CI 管道接走时同样按控制台码页转，否则日志里是乱码。
    真需要 UTF-8 输出就设 PYTHONIOENCODING=utf-8，这里不覆盖已有的显式设置。
    """
    if "PYTHONIOENCODING" in os.environ:
        return
    enc = "utf-8"
    try:
        import ctypes

        cp = ctypes.windll.kernel32.GetConsoleOutputCP()
        enc = {936: "gbk", 950: "big5", 65001: "utf-8"}.get(cp, "utf-8")
    except Exception:                                     # noqa: BLE001
        pass
    try:
        sys.stdout.reconfigure(encoding=enc, errors="replace")
        sys.stderr.reconfigure(encoding=enc, errors="replace")
    except Exception:                                     # noqa: BLE001
        pass


def main() -> int:
    _configure_stdout()
    ap = argparse.ArgumentParser()
    ap.add_argument("filters", nargs="*")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_S,
                    help=f"单个脚本的上限秒数（默认 {DEFAULT_TIMEOUT_S}）")
    args = ap.parse_args()

    files = discover(args.filters)
    if not files:
        print("[FAIL] 没有匹配的 test_*.py")
        return 2
    if args.list:
        for f in files:
            print(f.name)
        return 0

    print(f"共 {len(files)} 个脚本，单测上限 {args.timeout:g}s，解释器 {PY}\n")
    results = []
    for f in files:
        r = run_one(f, timeout_s=args.timeout)
        results.append(r)
        if r["ok"] and r.get("skip"):
            mark = "FIXT" if r.get("missing_fixture") else "SKIP"
        else:
            mark = "ok  " if r["ok"] else ("TIME" if r.get("timeout") else "FAIL")
        print(f"  [{mark}] {r['name']:<28} {r['note']:<9} {r['ms']:>7.0f}ms", flush=True)
        if r.get("skip"):
            print(f"         跳过：{r['skip_reason']}")
        if not r["ok"] and r.get("tail"):
            for ln in r["tail"].splitlines():
                print(f"         {ln}")

    bad = [r for r in results if not r["ok"]]
    skipped = [r for r in results if r["ok"] and r.get("skip")]
    missing = [r for r in skipped if r.get("missing_fixture")]
    clean_skipped = [r for r in skipped if not r.get("missing_fixture")]
    known = [r for r in bad if r["name"] in KNOWN_RED]
    real_bad = [r for r in bad if r["name"] not in KNOWN_RED]
    passed = [r for r in results if r["ok"] and not r.get("skip")]
    slow = sorted(results, key=lambda r: -r["ms"])[:3]

    print("\n" + "=" * 62)
    print(f"绿 {len(passed)} / 跳过 {len(skipped)} / 共 {len(results)}"
          f"（失败 {len(bad)}：已知 {len(known)}，真红 {len(real_bad)}"
          f"，缺夹具 {len(missing)}）")
    for r in clean_skipped:
        print(f"  [跳过]   {r['name']} —— {r['skip_reason']}")
    for r in missing:
        print(f"  [缺夹具] {r['name']} —— {r['skip_reason']}（打包/环境问题，不算通过）")
    for r in known:
        print(f"  [已知红] {r['name']} —— {KNOWN_RED[r['name']]}")
    for r in real_bad:
        tag = "[超时]" if r.get("timeout") else "[真红]"
        print(f"  {tag} {r['name']} {r['note']}"
              + ("   ← 它卡住了，不是断言失败；单独跑一遍看卡在哪" if r.get("timeout") else ""))
    print(f"  最慢三个： " + "、".join(f"{r['name']} {r['ms'] / 1000:.1f}s" for r in slow))
    print("=" * 62)
    return 0 if not real_bad and not missing else 1


if __name__ == "__main__":
    raise SystemExit(main())
