"""锐化的"闸门"该按什么开：尺寸 / 模糊档 / 全开 / 不开。

昨天量到的两件事互相打架：
  · 条件锐化（仅 grade>=2）对软帧有效（0.3735→0.2023）、对清晰帧零影响，但救不了 b02
    （b02 原片只有 12% 帧判 grade2，闸门根本没开）；
  · 全局锐化能把 b02 从 0.51 拉到 0.33，可小脸假样本（118px）会从 0.870 掉到 0.505。

所以今天问的是：**闸门换成"人脸尺寸"会不会两全**——脸够大才锐化，小脸保持原样。
四种策略在同一批补丁上比较：

    native        不锐化
    always        全开
    size>=160     只有人脸短边 >=160px 才锐化
    grade>=2      只有 degradation 判重度平滑才锐化（线上现用）

判据（同时看，不能只挑好看的）：
    ① 真人 p75 中位越低越好；② 假人中位越高越好；③ 间隔越大越好；
    ④ 小脸假样本（<160px）不能被削；⑤ b02 这个高分真人要明显下降。

用法：python tools/ab_sharpen_gate.py
"""
from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.core.degradation import estimate                      # noqa: E402
from tools.probe_face_variants import GEN_URL, from_video, p75_of, v_native, v_sharp  # noqa: E402
from tools.probe_fake_dist import read_key                        # noqa: E402

OUT = ROOT.parent / "鉴真基线测试" / "结果" / "锐化闸门A_B.csv"


def pick_fakes(video_dir: Path, want: int = 5) -> list[tuple[str, Path]]:
    """按工具名各取一条，尽量覆盖大脸/小脸。"""
    allmp4 = sorted((video_dir / "AI视频").rglob("*.mp4"))
    picked: list[tuple[str, Path]] = []
    for tag in ("A_换脸", "A_高逼真", "FF_换脸换声", "F_换脸换声", "B_换口型换声"):
        hit = [p for p in allmp4 if tag in str(p)]
        if hit:
            picked.append((f"假·{tag}", hit[0]))
        if len(picked) >= want:
            break
    return picked


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=8)
    args = ap.parse_args()

    vd = ROOT.parent / "鉴真基线测试" / "视频"
    reals = [
        ("真·p01", vd / "L0" / "L0-real--01_office-p01.mp4"),
        ("真·p02", vd / "L0" / "L0-real--02_office-p02.mp4"),
        ("真·p03", vd / "L0" / "L0-real--03_office-p03.mp4"),
        ("真·p04", vd / "L0" / "L0-real--04_office-p04.mp4"),
        ("真·p05", vd / "L0" / "L0-real--05_office-p05.mp4"),
        ("真·p06", vd / "L0" / "L0-real--06_office-p06.mp4"),
        ("真·p07", vd / "L0" / "L0-real--07_office-p07.mp4"),
        ("真·b01", vd / "B" / "B-real--01_src-b01.mp4"),
        ("真·b02", vd / "B" / "B-real--02b_src-b02.mp4"),
        ("真·b02软3", vd / "B" / "B-real--02b_soft3-b02.mp4"),
        ("真·b04", vd / "B" / "B-real--04_mid-b04.mp4"),
    ]
    items = reals + pick_fakes(vd)

    key = read_key()
    rows: list[dict] = []
    for name, path in items:
        if not Path(path).exists():
            print(f"[跳过] {name}：{path} 不存在")
            continue
        patches, face_px = from_video(str(path), args.n)
        if not patches:
            print(f"[跳过] {name}：没采到补丁")
            continue
        # 用中位档位代表这条片子（和线上"按帧判定"略有差异，这里是为了一次算完）
        grades = [estimate(p, face_px)["grade"] for p in patches]
        grade_med = int(np.median(grades))

        # 每个补丁只请求两次（原样 / 锐化），闸门策略只是"按条件挑哪一份"。
        # 早先每个策略都重算一遍 sharp，等于把上游请求数翻了 5 倍（一次跑 27 分钟）。
        s_native = [v_native(p) for p in patches]
        s_sharp = [v_sharp(p) for p in patches]

        def pick(cond) -> list[float]:
            return [sh if cond(i) else na for i, (na, sh) in enumerate(zip(s_native, s_sharp))]

        res: dict[str, float] = {}
        res["native"] = p75_of(s_native, key)[0]
        res["always"] = p75_of(s_sharp, key)[0]
        # 闸门阈值扫一遍：150 是 2026-12-03 新增（b04 三帧 159~162px 压在 160 上，
        # 差 1px 就不锐化 → 直接 0.75 误报；150 给它余量，代价是小脸假样本会被削）
        res["size>=150"] = p75_of(pick(lambda i: face_px >= 150), key)[0]
        res["size>=160"] = p75_of(pick(lambda i: face_px >= 160), key)[0]
        res["grade>=2"] = p75_of([sh if g >= 2 else na
                                  for na, sh, g in zip(s_native, s_sharp, grades)], key)[0]

        rows.append({"name": name, "face_px": face_px, "grade_med": grade_med,
                     **{k: round(v, 4) for k, v in res.items()}})
        print(f"{name:12s} face {face_px:3d}px g{grade_med}  " +
              "  ".join(f"{k} {v:.3f}" for k, v in res.items()))

    if not rows:
        return 1

    real = [r for r in rows if r["name"].startswith("真")]
    fake = [r for r in rows if r["name"].startswith("假")]
    small_fake = [r for r in fake if r["face_px"] < 160]

    print("\n=== 策略对比（真人 n=%d / 假人 n=%d）===" % (len(real), len(fake)))
    print("策略".ljust(12) + "真人中位".rjust(9) + "假人中位".rjust(9) + "间隔".rjust(8)
          + "b02".rjust(8) + "小脸假".rjust(9))
    for pol in ("native", "always", "size>=150", "size>=160", "grade>=2"):
        r = float(np.median([x[pol] for x in real]))
        f = float(np.median([x[pol] for x in fake])) if fake else float("nan")
        b02 = next((x[pol] for x in rows if x["name"] == "真·b02"), float("nan"))
        sf = float(np.median([x[pol] for x in small_fake])) if small_fake else float("nan")
        print(f"{pol:<12s}{r:>9.3f}{f:>9.3f}{f - r:>8.3f}{b02:>8.3f}{sf:>9.3f}")

    with OUT.open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    print(f"\n[写出] {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
