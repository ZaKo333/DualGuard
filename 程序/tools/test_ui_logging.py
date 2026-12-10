"""日志去噪回归：`MainWindow._src_key` 的分桶规则。

自动定位改成"每帧持续跟随"之后，人像框尺寸每帧都在 130~150 之间抖，
如果直接拿整串 `video_src` 比，界面日志会每秒刷十几行，把真正的告警挤掉。
这个测试钉住：抖动不换 key、模式变了才换 key。

用法：
    python tools\\test_ui_logging.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from client.ui import MainWindow  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, name: str, detail: str = "") -> None:
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  —— {detail}" if detail else ""))
    if not ok:
        FAILS.append(name)


def main() -> int:
    key = MainWindow._src_key

    print("== 1. 正常抖动不该换 key ==")
    a = key("自动定位人像区 131x404")
    b = key("自动定位人像区 146x423")
    c = key("自动定位人像区 150x425")
    check(a == b == c, "同一分桶内的尺寸抖动视为同一画面", f"{a} / {b} / {c}")

    print("== 2. 真变化要换 key ==")
    check(key("自动定位人像区 131x404") != key("自动定位人像区 400x404"),
          "尺寸跨桶（跨布局变化）会换 key")
    check(key("自动定位人像区 131x404") != key("手动框选 131x404"),
          "自动定位 → 手动框选会换 key")
    check(key("手动框选 131x404") != key("1024x751"),
          "手动框选 → 整窗（清掉 ROI）会换 key")

    print("== 3. 边界 ==")
    check(key("") is None, "空描述返回 None（不写日志）")
    check(key("某个没有尺寸的描述") == ("window", 0, 0), "缺少尺寸时仍按模式给 key")
    check(key("自动定位人像区 39x39") != key("自动定位人像区 41x41"),
          "bucket 边界两侧确实不同桶（39/40 归 0，41 归 1）")

    print()
    if FAILS:
        print(f"== 结论：{len(FAILS)} 项失败 ==")
        return 1
    print("== 结论：全部通过 ==")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
