"""`_level_of()` 的回归：账本里 level/p/generated 必须能取到。

为什么单独钉一个：它错的时候**不报错、不崩**，只是账本里每行 `level=null`。
后果是「检测统计」的命中数永远是 0、「历史回看」的结论列永远是「—」——
看上去像"那几场确实没判定"，其实是解析取错了层（12-09 就是这样，直到
`first_alarm_ms=16375` 与 `level=null` 并存才露出来）。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("SHENYING_TOKEN", "dev-token")

from server.api.main import _level_of  # noqa: E402

n_ok = 0
n_bad = 0


def check(cond, msg: str) -> None:
    global n_ok, n_bad
    if cond:
        n_ok += 1
        print(f"  [ok] {msg}")
    else:
        n_bad += 1
        print(f"  [XX] {msg}")


def main() -> int:
    print("一、真实回包形状（fused 里带 level + ema）")
    reply = {"seq": 12, "t": 1.0, "face": {"p": 0.9}, "audio": None,
             "fused": {"level": "high", "ema": 0.83, "basis": ["face"]},
             "latency_ms": 40}
    got = _level_of(json.dumps(reply))
    check(got.get("level") == "high", f"level=high（实际 {got.get('level')!r}）")
    check(got.get("p") == 0.83, f"p 取 fused.ema=0.83（实际 {got.get('p')!r}）")

    print("二、generated_alert 在 fused 里")
    reply2 = {"fused": {"level": "grey", "ema": 0.2,
                        "generated_alert": {"score": 9.85, "patch_px": 385}}}
    got2 = _level_of(json.dumps(reply2))
    check(got2.get("level") == "grey", "level=grey")
    check(got2.get("generated") == 9.85, f"generated 取 score=9.85（实际 {got2.get('generated')!r}）")

    print("三、顶层老格式仍能读（兼容）")
    old = {"level": "low", "p": 0.12, "generated_alert": {"score": -6.1}}
    got3 = _level_of(json.dumps(old))
    check(got3.get("level") == "low" and got3.get("p") == 0.12, "顶层 level/p 生效")
    check(got3.get("generated") == -6.1, "顶层 generated_alert 生效")

    print("四、fused 里的 p 优先于 ema")
    got4 = _level_of(json.dumps({"fused": {"level": "grey", "p": 0.5, "ema": 0.9}}))
    check(got4.get("p") == 0.5, "有 p 时不被 ema 覆盖")

    print("五、坏输入一律空 dict（不抛）")
    for bad in ("", None, "not json", "[1,2]", json.dumps({"fused": "x"})):
        try:
            r = _level_of(bad)
            ok = isinstance(r, dict)
        except Exception as e:  # noqa: BLE001
            ok = False
            print(f"    抛了 {type(e).__name__}: {e}")
        check(ok, f"输入 {bad!r} → 空 dict 且不抛")

    print()
    print(f"通过 {n_ok} / 失败 {n_bad}")
    return 0 if n_bad == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
