# -*- coding: utf-8 -*-
"""窗口行 kind 的契约测试（1号 12:50 定的口径）。

钉住三件事：
  1. 不变量：meeting 布尔恒等于 (kind == "meeting")；
  2. 播放器判据是「已知播放器进程 + 面积下限 + 标题非空」，不是只认 ApplicationFrameHost；
  3. 排序：meeting → media → other。

跑法：python 素材与源码\\tools\\test_capture_kind.py
"""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve()
SRC = HERE.parent.parent if HERE.parent.name == "tools" else HERE.parent
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import tools.capture_host as ch  # noqa: E402

fails: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    print(("  PASS  " if cond else "  FAIL  ") + name + (("   " + extra) if extra else ""))
    if not cond:
        fails.append(name)


print("== 1. 分类 ==")
cases = [
    ("蒸汽机车的快速会议", "wemeetapp.exe", 1022, 788, "meeting"),
    ("腾讯会议", "WeMeet.exe", 800, 600, "meeting"),
    ("Zoom Meeting", "Zoom.exe", 1200, 800, "meeting"),
    ("AF_p02_to_p01", "ApplicationFrameHost.exe", 916, 1408, "media"),
    ("movie.mkv", "vlc.exe", 1920, 1080, "media"),
    ("IMG_0001.JPG", "ApplicationFrameHost.exe", 420, 300, "other"),   # 太小
    ("QQ", "QQ.exe", 1362, 883, "other"),
    ("", "vlc.exe", 1920, 1080, "other"),                              # 没标题
    ("计算器", "ApplicationFrameHost.exe", 640, 480, "other"),          # UWP 但不是播放器尺寸内也无妨
]
for title, exe, w, h, want in cases:
    got = ch._kind(title, exe, w, h)
    check(f"{title or '(无标题)'} / {exe} / {w}x{h} -> {want}", got == want, f"实际 {got}")

print("== 2. 面积下限 480*270 ==")
check("479x270 不算播放器",
      ch._kind("a.mp4", "vlc.exe", 479, 270) == "other")
check("480x270 算播放器",
      ch._kind("a.mp4", "vlc.exe", 480, 270) == "media")

print("== 3. 真窗口：不变量 meeting == (kind == \"meeting\") ==")
try:
    rows = ch.list_windows()
except Exception as exc:  # noqa: BLE001 - 无窗口环境（CI）就跳过
    print(f"  SKIP  列不出窗口：{exc}")
    rows = []
if rows:
    bad = [r for r in rows if bool(r.get("meeting")) != (r.get("kind") == "meeting")]
    check(f"{len(rows)} 行全部满足不变量", not bad, str(bad[:2]))
    kinds = [r.get("kind") for r in rows]
    rank = {"meeting": 0, "media": 1, "other": 2}
    ordered = [rank.get(k, 9) for k in kinds]
    check("排序 meeting→media→other", ordered == sorted(ordered), str(kinds))
    check("每行都有 kind 字段", all(r.get("kind") for r in rows))
    print("  实测窗口：")
    for r in rows[:6]:
        print(f"    {r['kind']:<8} {r['width']}x{r['height']:<5} {r['exe'][:28]:<28} {r['title'][:24]}")

print()
print(f"结论：{'PASS' if not fails else 'FAIL'}（{len(fails)} 条失败）")
if fails:
    print("失败用例：" + "、".join(fails))
sys.exit(0 if not fails else 1)
