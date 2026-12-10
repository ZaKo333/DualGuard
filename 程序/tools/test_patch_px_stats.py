"""送检补丁尺寸的可观测性（2号 2026-12-07 23:05 Q2 的后半）。

背景：客户端 `max_width: 384` 会把大脸压到 384 补丁上限，而 `degradation._SIZE_BANDS`
与生成轴分档阈值都是按 384 标的，所以宽度**不能随便抬**。2号 的要求是
"不抬，但要能看见压了多少"——于是会话统计里多出 last/median/min 三个数。

这个文件钉住三件事：
    1. 空会话不报错（返 None，不是 0 —— 0 会被读成"补丁真的只有 0px"）；
    2. 只记最近 120 帧（更早的滚掉，否则长会话会无限长）；
    3. 中位数是"排序后取中间"（不是平均，也不是最后一条）。

跑法：``python tools/test_patch_px_stats.py``
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from server.core.session import SessionStats  # noqa: E402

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


def main() -> int:
    print("\n== 空会话 ==")
    s = SessionStats()
    st = s.patch_px_stats()
    check("空表三项都是 None", all(v is None for v in st.values()), str(st))
    snap = s.snapshot()
    check("snapshot 里也没有编造 0",
          snap["patch_px_last"] is None and snap["patch_px_min"] is None, str(snap["patch_px_last"]))

    print("\n== 正常几帧 ==")
    for v in (384, 384, 200, 260):
        s.patch_px_hist.append(v)
    st = s.patch_px_stats()
    check("last 是最新一帧", st["last"] == 260, str(st))
    check("median 排序取中（384,384,200,260 → 384）", st["median"] == 384, str(st))
    check("min 是历史最小（200）", st["min"] == 200, str(st))

    print("\n== 只留最近 120 帧 ==")
    s2 = SessionStats()
    for i in range(200):
        s2.patch_px_hist.append(100 + i)      # 100..299，只应留 180..299
    check("长度封顶 120", len(s2.patch_px_hist) == 120, str(len(s2.patch_px_hist)))
    check("最早那批已滚掉（min 不再是 100）", s2.patch_px_stats()["min"] == 180,
          str(s2.patch_px_stats()["min"]))
    check("last 仍是最新", s2.patch_px_stats()["last"] == 299, str(s2.patch_px_stats()["last"]))

    print("\n== 384 上限要看得出来（模拟客户端压过的补丁） ==")
    s3 = SessionStats()
    for _ in range(10):
        s3.patch_px_hist.append(384)          # 离线 512 → 客户端 384
    s3.patch_px_hist.append(160)              # 夹一帧小的（脸远）
    st = s3.patch_px_stats()
    check("median 落在 384（说明大头都被压到上限）", st["median"] == 384, str(st))
    check("min 抓得到那帧小的", st["min"] == 160, str(st))

    print()
    print(f"结果：{PASS} 通过 / {FAIL} 失败")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
