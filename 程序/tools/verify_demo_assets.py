"""核对 3 号 给的演示素材：12 张（6 生成 + 6 真人）在我这条链路上会不会照预期判定。

**这不是"完整链路"的替代品**，它走的是服务端判定前的那几段：
读图 → FaceDet → 人脸+22% 补丁 → 判定头 `analyze()` → 补丁尺寸分档阈值。
目的是两条（2号 指定的验收点）：
  ① 分数与徽标文案（+9.8 / +12.0 这种）对得上 3号 清单里的数；
  ② `lap_var` / 尺寸闸 别把 g233（279px）挡成 `not_supported`。
界面上的徽标渲染另用 `--ui` 单独截图确认（那条才是真·端到端）。

用法：
    python tools\\verify_demo_assets.py
    python tools\\verify_demo_assets.py --csv ..\\鉴真基线测试\\结果\\验收\\演示素材清单.csv
"""

from __future__ import annotations

import argparse
import csv
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

from client.facedet import FaceDet  # noqa: E402
from server.core import spsl  # noqa: E402
from server.core.face import generated_head  # noqa: E402
from server.core.session import _parse_thr_bands  # noqa: E402

DEFAULT_CSV = ROOT.parent / "鉴真基线测试" / "结果" / "验收" / "演示素材清单.csv"
# 图片本体不在 验收\ 里：生成图在 `模型资源\gen300\`，真人帧在
# `模型资源\real300\512\`（512 那档，和 3号 标定时同尺寸）。
CANDIDATE_DIRS = [
    ROOT.parent / "模型资源" / "gen300",
    ROOT.parent / "模型资源" / "real300" / "512",
]


def _resolve(name: str) -> Path | None:
    for d in CANDIDATE_DIRS:
        p = d / name
        if p.exists():
            return p
    return None


def _imread(path: Path):
    import cv2

    buf = np.fromfile(str(path), dtype=np.uint8)  # 中文路径必须走 fromfile
    return cv2.imdecode(buf, cv2.IMREAD_COLOR)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", default=str(DEFAULT_CSV))
    ap.add_argument("--min-patch", type=int,
                    default=int(os.getenv("SHENYING_GENERATED_MIN_PATCH", "200")))
    ap.add_argument("--min-lap", type=int,
                    default=int(os.getenv("SHENYING_GENERATED_MIN_LAP", "120")))
    ap.add_argument("--bands", default=os.getenv("SHENYING_GENERATED_THR_BANDS",
                                                "200:4.3,300:0.0"))
    args = ap.parse_args()

    if not Path(args.csv).exists():
        print(f"[SKIP] 素材清单不在本机：{args.csv}")
        print("       它属于开发树的 鉴真基线测试\\结果\\验收\\，产品包里没有；要跑请用 --csv 指定。")
        return 2

    bands = _parse_thr_bands(args.bands)
    generated_head.autoload("enforce")
    det = FaceDet(score_thr=0.6)

    def thr_for(px: int) -> float:
        # 与服务端一致：**遍历所有档、最后一个命中的生效**（等价于"取满足条件的最大下限档"）。
        # 先前这里写成命中第一个就 return，512px 会拿到 200 档的 +4.0——档越高越宽，
        # 早退会把大补丁按小补丁的阈值判。
        thr = float(os.getenv("SHENYING_GENERATED_THR", "0.0"))
        for lo, t in bands:
            if px >= lo:
                thr = t
        return thr

    rows = [r for r in csv.DictReader(open(args.csv, encoding="utf-8-sig"))
            if (r.get("picked") or "").strip() == "yes"]
    print(f"素材 {len(rows)} 条；分档 {args.bands}；闸门 patch>={args.min_patch} 且 lap>={args.min_lap}")
    print("-" * 96)
    print(f"{'文件':<26}{'期望':>8}{'实测':>9}{'补丁':>6}{'lap':>7}{'阈值':>7}  {'状态':<14}{'一致':>4}")

    bad = 0
    for r in rows:
        name = r["file"]
        path = _resolve(name)
        expect = float(r["score"]) if r.get("score") else None
        img = _imread(path) if path else None
        if img is None:
            print(f"{name:<26}{'—':>8}{'读不到':>9}")
            bad += 1
            continue
        boxes = det.detect(img) or []
        if not boxes:
            print(f"{name:<26}{expect!s:>8}{'无人脸':>9}    （FaceDet 都没找到，链路里也不会发帧）")
            bad += 1
            continue
        x, y, w, h, _c = max(boxes, key=lambda b: b[2] * b[3])
        pad = int(max(w, h) * 0.22)
        x0, y0 = max(0, x - pad), max(0, y - pad)
        x1, y1 = min(img.shape[1], x + w + pad), min(img.shape[0], y + h + pad)
        patch = np.ascontiguousarray(img[y0:y1, x0:x1])
        px = int(min(patch.shape[:2]))
        # 与服务端同口径：session.py 用 spsl.evidence(img) 的 lap_var（在**补丁原生**尺寸上算）
        lap = float(spsl.evidence(patch).get("lap_var") or 0.0)
        thr = thr_for(px)
        gate_ok = px >= args.min_patch and lap >= args.min_lap
        if not gate_ok:
            state, score = "not_supported(闸门)", None
            reason = f"patch={px}<{args.min_patch}" if px < args.min_patch else f"lap={lap:.0f}<{args.min_lap}"
            print(f"{name:<26}{expect!s:>8}{'—':>9}{px:>6}{lap:>7.0f}{thr:>+7.2f}  {state:<14}{reason}")
            bad += 1
            continue
        g = generated_head.analyze(patch)
        score = g.get("score")
        state = g.get("state")
        hit = score is not None and float(score) >= thr
        verdict = "suspected" if hit else "clear"
        diff = abs(float(score) - expect) if (score is not None and expect is not None) else -1
        ok = "OK" if (diff >= 0 and diff <= 1.0) else "差异"
        if ok != "OK":
            bad += 1
        print(f"{name:<26}{expect!s:>8}{(f'{float(score):+.2f}' if score is not None else '—'):>9}"
              f"{px:>6}{lap:>7.0f}{thr:>+7.2f}  {verdict:<14}{ok}")

    print("-" * 96)
    print(f"与 3号 清单偏差 >1.0 分 或 被闸门挡住的：{bad} 条")
    print("注：本脚本验的是「判定头 + 分档阈值」，界面徽标渲染需另跑客户端截图。")
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
