"""眨眼追踪器契约（2026-12-01，v3 判据）。

参数来自实测（7 条真人 + 1 条翻拍）：drop=0.20、close≤3 帧、recover=0.85、基线 1 秒、
窗口 30 秒。这些用例锁住的是"行为"，不是再次调参：该报的报、不该报的不报、
超时不算、窗口会过期、没脸不污染基线。
"""
from __future__ import annotations

import sys
from pathlib import Path

import cv2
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

    # 14. 整体位移（手机举着拍、画面抖）不能算眨眼：绝对能量会跟着抖，
    #     比值（眼区 / 脸颊参照带）必须基本不变。这是 2026-12-01 用户实测的假阳性。
    def face_frame(shift_y: int = 0, blink: bool = False) -> tuple[np.ndarray, list, tuple]:
        """合成一张"脸"：眼区横纹（睫毛/眼睑）、脸颊竖纹（参照带），整体亮度渐变。

        `blink=True` 表示闭眼：**把眼纹抹平**（真实闭眼是边缘消失），不是单纯调暗
        ——调暗会改变条纹与背景的对比方向，|Sobel| 反而不会降。
        """
        img = np.full((160, 160), 120, dtype=np.uint8)
        for x in range(30, 130, 8):
            img[95:150, x:x + 3] = 170
        if not blink:
            for y in range(52, 66, 4):
                img[y:y + 2, 40:120] = 210
        eyes = [(60, 58), (100, 58)]
        rect = (30.0, 20.0, 100.0, 130.0)
        if shift_y:
            img = np.roll(img, shift_y, axis=0)
            if shift_y > 0:
                img[:shift_y, :] = 120
            else:
                img[shift_y:, :] = 120
            # 关键：真实检测器会把框/关键点一起移过去，测试里也必须一起移
            eyes = [(x, y + shift_y) for x, y in eyes]
            rect = (rect[0], rect[1] + shift_y, rect[2], rect[3])
        return img, eyes, rect

    base, eyes, rect = face_frame()
    e0 = eye_energy(base, eyes, rect)
    moved = [eye_energy(*face_frame(shift_y=s)) for s in (1, 2, 1, 2, 1)]
    ratio_max = max(moved) / max(e0, 1e-6)
    ratio_min = min(moved) / max(e0, 1e-6)
    check(
        "整体位移不改变比值",
        0.90 <= ratio_min and ratio_max <= 1.10,
        f"比值在 {ratio_min:.2f}~{ratio_max:.2f}（应贴近 1.0）",
    )
    # 喂进追踪器：抖动序列不该产生任何一次"眨眼"
    tr = BlinkTracker(fps=fps, window_s=30.0)
    for i in range(int(fps * 20)):
        tr.push(eye_energy(*face_frame(shift_y=(i % 4) - 1)))
    check("手持抖动不报眨眼", tr.state()["count"] == 0, str(tr.state()))

    # 15. 真眨眼（眼纹消失、脸颊不动）仍然要记 1 次
    tr = BlinkTracker(fps=fps, window_s=30.0)
    for _ in range(int(fps * 3)):
        tr.push(eye_energy(*face_frame()))
    for _ in range(2):
        tr.push(eye_energy(*face_frame(blink=True)))
    for _ in range(int(fps * 2)):
        tr.push(eye_energy(*face_frame()))
    check("真眨眼仍记 1 次", tr.state()["count"] == 1, str(tr.state()))

    # 16. 没有脸框时退回绝对能量（老行为），不抛异常
    check("缺脸框仍可用", eye_energy(base, eyes) > 1.0, f"{eye_energy(base, eyes)}")

    # 17. 位移估计：整体平移 3px 要估出来（眼框靠它跟随，否则会采到眉毛）
    from shared.blink import estimate_shift, shift_eyes

    base160 = np.full((160, 160), 120, dtype=np.uint8)
    for y in range(52, 66, 4):
        base160[y:y + 2, 40:120] = 210
    for x in range(30, 130, 8):
        base160[95:150, x:x + 3] = 170
    moved = np.roll(base160, 3, axis=1)
    moved[:, :3] = 120
    small_a = cv2.resize(base160, (96, 96), interpolation=cv2.INTER_AREA)
    small_b = cv2.resize(moved, (96, 96), interpolation=cv2.INTER_AREA)
    dx, dy, ok = estimate_shift(small_a, small_b)
    check("位移估计方向正确", ok and dx > 0.5 and abs(dy) < 1.5, f"dx={dx:.2f} dy={dy:.2f} ok={ok}")
    eyes2, rect2 = shift_eyes([(60.0, 58.0), (100.0, 58.0)], (30.0, 20.0, 100.0, 130.0), 5.0, -2.0)
    check("平移眼框一致", eyes2 == [(65.0, 56.0), (105.0, 56.0)] and rect2[:2] == (35.0, 18.0),
          f"{eyes2} {rect2}")

    # 18. 端到端模拟：手机每帧漂移 2px、脸本身不眨眼 → 锚定后仍应 0 次
    tr = BlinkTracker(fps=fps, window_s=30.0)
    eyes_cur = [(60.0, 58.0), (100.0, 58.0)]
    rect_cur = (30.0, 20.0, 100.0, 130.0)
    prev_small = None
    for i in range(int(fps * 15)):
        shift = 2
        img_i = np.roll(base160, (i * shift) % 12, axis=1)
        img_i[:, :(i * shift) % 12] = 120
        small_i = cv2.resize(img_i, (96, 96), interpolation=cv2.INTER_AREA)
        d_x, d_y, ok_i = estimate_shift(prev_small, small_i)
        if ok_i:
            eyes_cur, rect_cur = shift_eyes(eyes_cur, rect_cur, d_x * 160 / 96, d_y * 160 / 96)
        prev_small = small_i
        tr.push(eye_energy(img_i, eyes_cur, rect_cur))
    check("漂移 15 秒不误报", tr.state()["count"] == 0, str(tr.state()))

    print(f"\n{'=' * 60}")
    print(f"PASS {len(PASS)} / {len(PASS) + len(FAIL)}")
    for p in PASS:
        print(f"  [ok] {p}")
    for f in FAIL:
        print(f"  [FAIL] {f}")
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
