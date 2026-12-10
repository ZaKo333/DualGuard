"""整脸生成轴的"可见性"契约（2号 2026-12-07 23:05 方案 2）。

为什么单独测试：**这条轴加载失败是静默的**——7 个改动点里漏一个，界面就退回
「未出结论」，而"未出结论"读起来像"大概率是真人"。这个文件把三处钉住：

    /healthz              → generated_available / generated_reason
    /api/sessions fused   → generated_available / generated_reason
    客户端证据明细         → 轴没连上时写「生成轴未连接：<原因>」

前两条走真实 HTTP（服务在跑才有意义），第三条只校文案常量与分支存在性
（界面渲染要 QApplication，单测里不启动 GUI）。

跑法：``python tools/test_generated_healthz.py``
服务没起时打印 SKIP 并返回 0（run_tests 会把它记成"跳过"，不算绿也不算红）。
"""

from __future__ import annotations

import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

BASE = "http://127.0.0.1:8000"

PASS = 0
FAIL = 0


def check(name: str, cond: bool, extra: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [ok] {name}")
    else:
        FAIL += 1
        print(f"  [XX] {name}  {extra}")


def _token() -> str:
    """从 secrets.bat 取令牌（与 demo_check / demo_pair_run 同一读法）。"""
    try:
        raw = (ROOT / "secrets.bat").read_text(encoding="gbk", errors="ignore")
    except OSError:
        return ""
    m = re.search(r'set\s+"?SHENYING_TOKEN=([^\s"]+)', raw)
    return m.group(1) if m else ""


def _get(path: str, token: str) -> dict | None:
    req = urllib.request.Request(BASE + path, headers={"X-API-Key": token})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        print(f"    HTTP {exc.code} {path}")
        return None
    except OSError as exc:
        print(f"    {type(exc).__name__}: {exc}")
        return None


def main() -> int:
    token = _token()
    # 重试一次：2026-12-09 全量套件里出现过一次 SKIP（单跑 10/10 通过），
    # 多半是别的用例正好在重启/占满 8000 时的瞬时失败。瞬时失败被记成"跳过"
    # 等于把这条回归悄悄关掉，所以先隔 1.5 秒再试一次，还不行才真跳过。
    health = _get("/healthz", token)
    if health is None:
        time.sleep(1.5)
        health = _get("/healthz", token)
    if health is None:
        print("SKIP 服务端 8000 没在跑（或没响应），跳过本用例")
        return 0

    print("\n== /healthz 暴露生成轴可用性 ==")
    check("/healthz 回 ok=True", health.get("ok") is True, str(health)[:120])
    check("有 generated_available 字段", "generated_available" in health,
          str(sorted(health))[:160])
    check("generated_available 是布尔", isinstance(health.get("generated_available"), bool),
          repr(health.get("generated_available")))
    check("有 generated_reason 字段（字符串，可空）",
          isinstance(health.get("generated_reason"), str),
          repr(health.get("generated_reason")))
    # 本机装了判定头，正常应为 True；这里只断言"与 reason 自洽"，不硬性要求 True
    # （比赛关闸时 MODE=off 也是合法状态）。
    avail = health.get("generated_available")
    reason = health.get("generated_reason") or ""
    check("可用性与原因自洽（False 时必须有原因）", bool(avail) or bool(reason),
          f"available={avail} reason={reason!r}")

    print("\n== 会话快照里也要带（否则界面拿不到） ==")
    d = _get("/api/sessions", token)
    if d is None:
        check("/api/sessions 可取", False)
    else:
        rows = (d.get("live") or []) + (d.get("recent") or [])
        check("/api/sessions 可取", isinstance(d, dict), str(d)[:100])
        if not rows:
            print("    （当前没有会话，跳过 fused 字段检查）")
        else:
            snap = rows[0]
            # fused 在 ws 下行里；REST 的 sessions 概要可能不带，允许两种情况
            fused = snap.get("fused") or {}
            if fused:
                check("fused 带 generated_available", "generated_available" in fused,
                      str(sorted(fused))[:160])
            else:
                print("    （这条会话的 REST 概要没有 fused，字段检查交给真机冒烟）")

    print("\n== 客户端：第三态文案存在 ==")
    ui = (ROOT / "client" / "ui.py").read_text(encoding="utf-8")
    check("证据明细里有「生成轴未连接」分支", "生成轴未连接" in ui)
    check("该分支用 WARN 色（不是灰）", re.search(
        r'生成轴未连接\{why\}"\s*,\s*WARN', ui) is not None)
    pipe = (ROOT / "client" / "pipeline.py").read_text(encoding="utf-8")
    check("Snapshot 有 generated_available 字段", "generated_available: bool | None" in pipe)
    check("解析时按字段存在性判断（旧服务端不误报）",
          '"generated_available" in fused' in pipe)

    print()
    print(f"结果：{PASS} 通过 / {FAIL} 失败")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
