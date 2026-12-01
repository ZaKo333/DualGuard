"""统一测试入口：跑 `tools/test_*.py`，输出一张汇总表。

为什么需要：19 个契约脚本全靠人记，改一处代码不知道要跑哪几个，结果就是"只跑
刚改的那个"——这次眨眼改完漏跑 `test_static_verdict` 才发现契约变了。这里把
"有哪些、过没过、跑了多久、失败在哪行"一次说清。

用法：
    python tools\\run_tests.py            # 全跑
    python tools\\run_tests.py blink roi  # 只跑名字里含这些词的
    python tools\\run_tests.py --list     # 只列不跑

退出码：全绿 0，有红 1（可以直接接进 CI / pre-commit）。
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
PY = sys.executable
TIMEOUT_S = 600

# 已知会红、且原因已记录的脚本：不算失败，但要显眼地挂在最后一行。
# 2026-12-01 起为空——`test_liveness_flow` 已按"动作数由 ACTIONS_PER_CHALLENGE 决定"
# 的口径改过（活体不在产品链路，测试只保证服务还能跑），现在 20/20 全绿。
# 若以后又出现"确实是已知问题"的红，把条目加回来并写清原因，别直接放宽断言。
KNOWN_RED: dict[str, str] = {}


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


def run_one(path: Path) -> dict:
    t0 = time.perf_counter()
    try:
        cp = subprocess.run([PY, str(path)], cwd=str(ROOT), capture_output=True,
                            text=True, encoding="utf-8", errors="replace",
                            timeout=TIMEOUT_S)
        out = (cp.stdout or "") + (cp.stderr or "")
        code = cp.returncode
    except subprocess.TimeoutExpired:
        return {"name": path.stem, "ok": False, "note": f"超时 >{TIMEOUT_S}s",
                "ms": TIMEOUT_S * 1000, "tail": ""}
    dt = (time.perf_counter() - t0) * 1000
    ok_n, total = parse_summary(out)
    ok = code == 0 and (ok_n is None or ok_n == total)
    tail = "\n".join([ln for ln in out.strip().splitlines()
                      if ("FAIL" in ln or "Traceback" in ln or "Error" in ln)][:6])
    return {"name": path.stem, "ok": ok, "note": "" if total is None else f"{ok_n}/{total}",
            "ms": dt, "tail": tail, "code": code}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("filters", nargs="*")
    ap.add_argument("--list", action="store_true")
    args = ap.parse_args()

    files = discover(args.filters)
    if not files:
        print("[FAIL] 没有匹配的 test_*.py")
        return 2
    if args.list:
        for f in files:
            print(f.name)
        return 0

    print(f"共 {len(files)} 个脚本，解释器 {PY}\n")
    results = []
    for f in files:
        r = run_one(f)
        results.append(r)
        mark = "ok  " if r["ok"] else "FAIL"
        print(f"  [{mark}] {r['name']:<28} {r['note']:<9} {r['ms']:>7.0f}ms", flush=True)
        if not r["ok"] and r.get("tail"):
            for ln in r["tail"].splitlines():
                print(f"         {ln}")

    bad = [r for r in results if not r["ok"]]
    known = [r for r in bad if r["name"] in KNOWN_RED]
    real_bad = [r for r in bad if r["name"] not in KNOWN_RED]

    print("\n" + "=" * 62)
    print(f"绿 {len(results) - len(bad)} / 共 {len(results)}"
          f"（失败 {len(bad)}：已知 {len(known)}，真红 {len(real_bad)}）")
    for r in known:
        print(f"  [已知红] {r['name']} —— {KNOWN_RED[r['name']]}")
    for r in real_bad:
        print(f"  [真红]   {r['name']} {r['note']}")
    print("=" * 62)
    return 0 if not real_bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
