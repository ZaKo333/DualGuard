"""眨眼追踪器契约（2026-12-01，v3 判据）。

参数来自实测（7 条真人 + 1 条翻拍）：drop=0.20、close≤3 帧、recover=0.85、基线 1 秒、
窗口 30 秒。这些用例锁住的是"行为"，不是再次调参：该报的报、不该报的不报、
超时不算、窗口会过期、没脸不污染基线。
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server.core.blink import BlinkTracker, eye_energy  # noqa: E402

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    (PASS if cond else FAIL).append(f"{name}{(' — ' + detail) if detail and not cond else ''}")


def feed(tr: BlinkTracker, values: list[float]) -> None:
    for v in values:
        tr.push(v)


def main() -> int:
    fps = 12.0

    # 1. 平稳（一直睁眼）→ 0 次，且冷却结束后 state=none
    tr = BlinkTracker(fps=fps)
    feed(tr, [100.0] * int(fps * 25))
    st = tr.state()
    check("平稳不误报", st["count"] == 0 and st["state"] == "none", str(st))

    # 2. 一次标准眨眼：跌到 60%、两帧后回升 → 1 次
    tr = BlinkTracker(fps=fps)
    feed(tr, [100.0] * int(fps * 3))
    feed(tr, [60.0, 62.0, 100.0])
    feed(tr, [100.0] * int(fps * 3))
    check("单次眨眼计 1", tr.state()["count"] == 1, str(tr.state()))

    # 3. 连着下探但每次都在 3 帧内回升 → 各记一次（连续眨眼不该被吞）
    tr = BlinkTracker(fps=fps)
    feed(tr, [100.0] * 36)
    for _ in range(3):
        feed(tr, [60.0, 60.0, 100.0])
        feed(tr, [100.0] * 12)
    check("连续三次眨眼记 3", tr.state()["count"] == 3, str(tr.state()))

    # 4. 一直低着（眯眼/被抹平）超过 3 帧 → 不算眨眼
    tr = BlinkTracker(fps=fps)
    feed(tr, [100.0] * 36)
    feed(tr, [70.0] * 12)
    feed(tr, [100.0] * 24)
    check("长时间低不算", tr.state()["count"] == 0, str(tr.state()))

    # 5. 跌幅不足（只掉 5%）→ 不算
    tr = BlinkTracker(fps=fps)
    feed(tr, [100.0] * 36)
    feed(tr, [95.0, 95.0, 100.0])
    check("跌幅不足不算", tr.state()["count"] == 0, str(tr.state()))

    # 6. 30 秒窗口会过期
    tr = BlinkTracker(fps=fps, window_s=30.0)
    feed(tr, [100.0] * 36)
    feed(tr, [60.0, 60.0, 100.0])
    feed(tr, [100.0] * int(fps * 34))
    check("超过 30s 的事件过期", tr.state()["count"] == 0, str(tr.state()))

    # 7. 预热期不下"没眨眼"的结论（30s 窗口 → 20s 以下算预热）
    tr = BlinkTracker(fps=fps, window_s=30.0)
    feed(tr, [100.0] * int(fps * 5))
    check("预热期 state=warming", tr.state()["state"] == "warming", str(tr.state()))

    # 8. nan（这一帧没脸）不打断基线，也不产生事件
    tr = BlinkTracker(fps=fps)
    feed(tr, [100.0] * 36)
    feed(tr, [float("nan")] * 5)
    feed(tr, [100.0] * 36)
    check("nan 不产生事件", tr.state()["count"] == 0, str(tr.state()))

    # 9. eye_energy：平坦区域接近 0；有横条纹（模拟眼睑/睫毛）时很高
    gray = np.full((120, 120), 128, dtype=np.uint8)
    eyes = [(45, 50), (75, 50)]
    stripes = gray.copy()
    stripes[46:54, 32:112] = 255
    e_flat = eye_energy(gray, eyes)
    e_stripe = eye_energy(stripes, eyes)
    check("平坦区域能量≈0", e_flat < 1.0, f"{e_flat}")
    check("条纹区域能量高", e_stripe > 50, f"{e_stripe}")

    # 10. 没有关键点时返回 nan（而不是 0，0 会被当成"闭眼"）
    check("缺关键点返回 nan", eye_energy(gray, None) != eye_energy(gray, None))

    # 11. 眼睛一直测不到（侧脸/逆光/镜框挡眼）→ unknown，不能报"没眨眼"
    tr = BlinkTracker(fps=fps, window_s=30.0)
    feed(tr, [float("nan")] * int(fps * 25))
    st = tr.state()
    check("全程测不到=unknown", st["state"] == "unknown", str(st))
    check("unknown 时 cover≈0", st.get("cover", 1.0) < 0.01, str(st))

    # 12. 只有少数帧测到（<50%）也是 unknown：不足以断言"没眨眼"
    tr = BlinkTracker(fps=fps, window_s=30.0)
    feed(tr, [float("nan")] * int(fps * 20))
    feed(tr, [100.0] * int(fps * 6))
    check("覆盖率不足=unknown", tr.state()["state"] == "unknown", str(tr.state()))

    # 13. 覆盖率够且真的没眨 → none（这才是"照常给结论"的那一档）
    tr = BlinkTracker(fps=fps, window_s=30.0)
    feed(tr, [100.0] * int(fps * 25))
    check("看清了但没眨=none", tr.state()["state"] == "none", str(tr.state()))

    print(f"\n{'=' * 60}")
    print(f"PASS {len(PASS)} / {len(PASS) + len(FAIL)}")
    for p in PASS:
        print(f"  [ok] {p}")
    for f in FAIL:
        print(f"  [FAIL] {f}")
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
