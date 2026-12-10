"""条件锐化离线回放：只在"被判明显发糊"的帧上做 USM，其余帧原样送。

为什么需要这个脚本：`client/capture.py` 里已经实现"仅软帧锐化"，但线上默认值
0.8 没有离线证据。`ab_face_sharpen.py` 比的是"全局锐化 vs 原样"，结论是不能
全局开（AUC 0.899→0.882，中等证据被削）。这里换成条件锐化，看同样的指标会
变成什么——只有这一步做完，才有资格谈默认值。

判据与线上一致：
- 抽样：4fps、8 帧一批、t0 = min(1s, 5% 时长)（见 tools/sample_spec.py）
- 补丁：人脸 + 22% 边距，原生分辨率（不缩放，缩放会把指纹抹掉）
- 退化：server.core.degradation.estimate(patch, face_px)["grade"]
- 锐化：cv2.GaussianBlur(σ=1.2) + addWeighted(1+a, -a)，与 client/capture.py 同参
- 分数：上游 /api/v1/detect/cascade 的 per_frame p75

用法：
    python tools/replay_cond_sharpen.py --fakes 6 --out "..\\鉴真基线测试\\结果\\cond_sharpen.csv"
    python tools/replay_cond_sharpen.py --limit 3      # 冒烟
"""

from __future__ import annotations

import argparse
import csv
import json
import statistics
import sys
from pathlib import Path

import cv2

BASE = Path(__file__).resolve().parents[1]
ROOT = BASE.parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(BASE / "tools"))

from client.facedet import FaceDet                      # noqa: E402
from server.core.degradation import estimate as degrade  # noqa: E402
import sample_spec as S                                  # noqa: E402

VIDEO = ROOT / "鉴真基线测试" / "视频"
REAL_DIR = VIDEO / "L0"
FAKE_DIR = VIDEO / "AI视频"
VOICE_ONLY = {"E_只换声", "RF"}          # 脸是真脸的，不能进人脸 AUC


def usm(bgr, amount: float = 0.8, sigma: float = 1.2):
    """与 client/capture.py 完全同参：bgr*(1+a) - a*blur(bgr)。"""
    blur = cv2.GaussianBlur(bgr, (0, 0), sigma)
    return cv2.addWeighted(bgr, 1.0 + amount, blur, -amount, 0)


def score(patch, url: str, key: str, det: FaceDet | None, cond: bool) -> tuple[float | None, int]:
    """送一批（1 张也算一批）补丁，返回 (p75, 被锐化的帧数)。

    这里刻意一张一张送：条件锐化是逐帧判的，凑成 8 帧一批就没法逐帧决定，
    而且上游的 per_frame 会随批内其它帧变化（aggregated_over）。
    """
    h, w = patch.shape[:2]
    grade = int(degrade(patch, int(min(w, h))).get("grade", 0))
    sharpened = 0
    if cond and grade >= 2:
        patch = usm(patch)
        sharpened = 1
    vals = S.post_batch([patch], url, key)
    return (vals[0] if vals else None), sharpened


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:20091", help="上游基址（不要带 /api/...）")
    ap.add_argument("--fakes", type=int, default=6, help="每个工具抽几条假样本")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 条（冒烟用）")
    ap.add_argument("--out", default=str(ROOT / "鉴真基线测试" / "结果" / "cond_sharpen.csv"))
    args = ap.parse_args()

    key = S.read_key()
    if not key:
        print("[FAIL] secrets.bat 里没有 SHENYING_RECHECK_KEY")
        return 2

    det = FaceDet()
    rows: list[dict] = []

    # ---- 真人：全部 7 条 ----
    for p in sorted(REAL_DIR.glob("*.mp4")):
        rows.append({"clip": p.name, "cls": "real", "tool": "L0", "path": p})

    # ---- 假：按工具分层抽样 ----
    by_tool: dict[str, list[Path]] = {}
    for p in sorted(FAKE_DIR.rglob("*.mp4")):
        tool = p.parent.name
        if tool in VOICE_ONLY:
            continue
        by_tool.setdefault(tool, []).append(p)
    for tool, items in sorted(by_tool.items()):
        rows.extend({"clip": p.name, "cls": "fake", "tool": tool, "path": p}
                    for p in items[: args.fakes])

    if args.limit:
        rows = rows[: args.limit]

    print(f"样本 {len(rows)} 条（真人 {sum(1 for r in rows if r['cls']=='real')} / "
          f"假 {sum(1 for r in rows if r['cls']=='fake')}），工具 {len(by_tool)} 个")
    print(f"{'#':>3} {'类别':<5} {'工具':<12} {'人脸':>4} {'档':>2} {'原样':>6} {'条件锐化':>8} {'锐化帧':>5}")

    out: list[dict] = []
    for i, r in enumerate(rows, 1):
        cap, fps, nfr = S.open_video(r["path"])
        if cap is None:
            print(f"{i:>3} [SKIP] 打不开 {r['clip']}")
            continue
        dur_s = (nfr / fps) if fps > 0 and nfr > 0 else 0.0
        t0 = min(1.0, 0.05 * dur_s) if dur_s > 0 else 0.0
        # 坑：sample_frames 的第 3 个参数是**总帧数**（它自己用 N_FRAMES 决定抽几帧），
        # 传成"要抽几帧"会让 dur 变成 8/fps，一算 t0 就超出时长、返回空列表。
        frames = S.sample_frames(cap, fps, nfr, t0)
        cap.release()

        pats = []
        for _t, fr in frames:
            pat, _box = S.face_patch(fr, det)
            if pat is not None:
                pats.append(pat)
        if not pats:
            print(f"{i:>3} {r['cls']:<5} {r['tool']:<12} {'-':>4}  无脸（抽到 {len(frames)} 帧）")
            continue

        face_px = int(statistics.median([min(p.shape[0], p.shape[1]) for p in pats]))
        grades = [int(degrade(p, face_px).get("grade", 0)) for p in pats]

        # 两条臂用同一批补丁，只有"是否锐化"这一个变量不同
        v_native = [v for v in (S.post_batch(pats, args.url, key) or []) if v is not None]
        sharp_pats, n_sharp = [], 0
        for p, g in zip(pats, grades):
            if g >= 2:
                sharp_pats.append(usm(p))
                n_sharp += 1
            else:
                sharp_pats.append(p)
        v_cond = [v for v in (S.post_batch(sharp_pats, args.url, key) or []) if v is not None]

        p_native = S.pct(v_native, 0.75) if v_native else None
        p_cond = S.pct(v_cond, 0.75) if v_cond else None
        rec = {
            "clip": r["clip"], "cls": r["cls"], "tool": r["tool"],
            "face_px": face_px, "n_frames": len(pats),
            "grade_median": int(statistics.median(grades)),
            "sharpened_frames": n_sharp,
            "p75_native": None if p_native is None else round(p_native, 4),
            "p75_cond": None if p_cond is None else round(p_cond, 4),
        }
        out.append(rec)
        print(f"{i:>3} {r['cls']:<5} {r['tool']:<12} {face_px:>4} {rec['grade_median']:>2} "
              f"{(p_native if p_native is not None else float('nan')):>6.3f} "
              f"{(p_cond if p_cond is not None else float('nan')):>8.3f} {n_sharp:>5}")

    dst = Path(args.out)
    dst.parent.mkdir(parents=True, exist_ok=True)
    with dst.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(out[0].keys()))
        w.writeheader()
        w.writerows(out)

    # ---- 汇总：只算换脸类 vs 真人 ----
    reals = [r["p75_native"] for r in out if r["cls"] == "real" and r["p75_native"] is not None]
    rc = [r["p75_cond"] for r in out if r["cls"] == "real" and r["p75_cond"] is not None]
    fakes = [r["p75_native"] for r in out if r["cls"] == "fake" and r["p75_native"] is not None]
    fc = [r["p75_cond"] for r in out if r["cls"] == "fake" and r["p75_cond"] is not None]

    def auc(pos, neg) -> float | None:
        if not pos or not neg:
            return None
        s = 0.0
        for a in pos:
            for b in neg:
                s += 1.0 if a > b else (0.5 if a == b else 0.0)
        return s / (len(pos) * len(neg))

    def ge(vals, t) -> int:
        return sum(1 for v in vals if v >= t)

    print("\n=== 汇总（换脸类 vs 真人，工作点 0.70）===")
    if not reals or not fakes:
        print(f"[跳过汇总] 真人 {len(reals)} 条 / 换脸 {len(fakes)} 条，缺一类就算不了 AUC")
        print(f"明细已写 {dst}")
        return 0
    print(f"真人 n={len(reals)}: 原样中位 {statistics.median(reals):.3f} / 条件锐化 {statistics.median(rc):.3f}"
          f" | ≥0.70: {ge(reals,0.7)} → {ge(rc,0.7)}")
    print(f"假   n={len(fakes)}: 原样中位 {statistics.median(fakes):.3f} / 条件锐化 {statistics.median(fc):.3f}"
          f" | ≥0.70: {ge(fakes,0.7)} → {ge(fc,0.7)}")
    print(f"AUC: 原样 {auc(fakes, reals)} → 条件锐化 {auc(fc, rc)}")
    n_sh = sum(1 for r in out if r["sharpened_frames"])
    print(f"被锐化过的样本 {n_sh}/{len(out)} 条；明细 {dst}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
