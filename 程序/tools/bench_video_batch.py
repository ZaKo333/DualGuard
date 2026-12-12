"""批量跑「生成人脸轴」：一个视频目录 → 每段命中/不命中、第几秒命中、分数区间。

口径与线上一致（`server/core/session.py` 的生成轴 + `configs/server.yaml` 的分档阈值）：
  每 step 秒取一帧（最多 --frames 帧）→ FaceDet 取最大脸 → 四周扩 0.22×max(w,h)
  → 短边缩到 384 → JPEG q80 → `generated_head.analyze()` 拿分数
  分档阈值：补丁短边 >=300px → +0.0；>=200px → +4.3；<200px 不下结论（记 gate）

跑法：
    python tools\\bench_video_batch.py                       # A_换脸 全量
    python tools\\bench_video_batch.py --dirs A_换脸 A_高逼真 --frames 12
"""

from __future__ import annotations

import argparse
import csv
import json
import statistics
import sys
import time
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "server" / "core" / "face"))
sys.path.insert(0, str(ROOT / "client"))

import score_generated as sg  # noqa: E402
import generated_head as gh  # noqa: E402
from facedet import FaceDet  # noqa: E402

VIDEO_ROOT = ROOT.parent / "鉴真基线测试" / "视频" / "AI视频" / "AI视频"
SHORT_SIDE = 384
BANDS = ((300, 0.0), (200, 4.3))       # (补丁短边下限, 阈值)
GATE_PX = 200


def thr_for(px: int) -> float | None:
    for lo, thr in BANDS:
        if px >= lo:
            return thr
    return None


def resize_short(img: np.ndarray, px: int = SHORT_SIDE) -> np.ndarray:
    h, w = img.shape[:2]
    s = min(h, w)
    if s <= px:
        return img
    k = px / float(s)
    return cv2.resize(img, (max(1, int(round(w * k))), max(1, int(round(h * k)))),
                      interpolation=cv2.INTER_AREA)


def read_frames(path: Path, step_s: float, limit: int) -> list[tuple[float, np.ndarray]]:
    cap = cv2.VideoCapture(str(path))
    out: list[tuple[float, np.ndarray]] = []
    if not cap.isOpened():
        return out
    fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    dur = (total / fps) if fps else 0.0
    t = 0.0
    while t < max(dur, 0.1) and len(out) < limit:
        cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000.0)
        ok, frame = cap.read()
        if not ok or frame is None:
            break
        out.append((t, frame))
        t += step_s
    cap.release()
    return out


def score_clip(path: Path, det: FaceDet, step_s: float, limit: int) -> dict:
    frames = read_frames(path, step_s, limit)
    scores: list[dict] = []
    no_face = 0
    for ts, frame in frames:
        boxes = det.detect(frame, rotations=False) or []
        if not boxes:
            boxes = det.detect(frame, rotations=True) or []
        if not boxes:
            no_face += 1
            continue
        box = max(boxes, key=lambda b: b[2] * b[3])
        patch = sg.face_patch(frame, box)
        if patch is None:
            no_face += 1
            continue
        patch = resize_short(patch)
        patch = sg.jpeg_roundtrip(patch, 80)
        o = gh.analyze(patch)
        sc = o.get("score")
        px = int(min(patch.shape[:2]))
        thr = thr_for(px)
        scores.append({
            "ts": round(ts, 1),
            "score": sc,
            "px": px,
            "thr": thr,
            "hit": bool(sc is not None and thr is not None and sc >= thr),
            "state": o.get("state"),
            "reason": (o.get("reason") or "")[:60],
        })
    judged = [s for s in scores if s["score"] is not None and s["thr"] is not None]
    vals = [s["score"] for s in judged]
    first = next((s["ts"] for s in scores if s["hit"]), None)
    return {
        "clip": path.name,
        "frames_sampled": len(frames),
        "patches": len(scores),
        "judged": len(judged),
        "no_face": no_face,
        "hit": bool(first is not None),
        "first_hit_s": first,
        "score_min": round(min(vals), 2) if vals else None,
        "score_p50": round(statistics.median(vals), 2) if vals else None,
        "score_max": round(max(vals), 2) if vals else None,
        "px_p50": int(statistics.median([s["px"] for s in scores])) if scores else 0,
        "rows": scores,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dirs", nargs="*", default=["A_换脸"])
    ap.add_argument("--frames", type=int, default=20, help="每段最多取几帧")
    ap.add_argument("--step", type=float, default=1.0, help="取样间隔（秒）")
    ap.add_argument("--csv", default="")
    ap.add_argument("--json", default="")
    a = ap.parse_args()

    ok, msg = gh.autoload("enforce")
    if not ok:
        print(f"[FATAL] 生成轴加载失败：{msg}")
        return 2
    gh.configure("enforce", 0.0)
    det = FaceDet()
    print(f"[info] 生成轴就绪；目录 {a.dirs}；每段 <= {a.frames} 帧、间隔 {a.step}s")

    all_rows: list[dict] = []
    summary: list[dict] = []
    for name in a.dirs:
        d = Path(name)
        if not d.is_absolute():
            d = VIDEO_ROOT / name
        if not d.is_dir():                      # 真人组在上一层（视频\L0 等），允许直接给绝对路径
            d = ROOT.parent / "鉴真基线测试" / "视频" / name
        vids = sorted([p for p in d.glob("*.mp4")]) if d.is_dir() else []
        print(f"\n=== {name}：{len(vids)} 段 ===")
        rows = []
        t0 = time.time()
        for i, v in enumerate(vids, 1):
            r = score_clip(v, det, a.step, a.frames)
            r["group"] = name
            rows.append(r)
            flag = "HIT " if r["hit"] else "miss"
            print(f"  [{i:2d}/{len(vids)}] {flag} {r['clip'][:44]:<44} "
                  f"判定 {r['judged']:2d} 无脸 {r['no_face']:2d} "
                  f"首警 {r['first_hit_s']} 分 {r['score_p50']} (max {r['score_max']})", flush=True)
        hits = [r for r in rows if r["hit"]]
        firsts = [r["first_hit_s"] for r in hits if r["first_hit_s"] is not None]
        p50s = [r["score_p50"] for r in rows if r["score_p50"] is not None]
        judged_rows = [r for r in rows if r["judged"] > 0]
        px_med = (int(statistics.median([r["px_p50"] for r in judged_rows]))
                  if judged_rows else None)
        # 一段都没判出来时不要写 0.00：那是"没判"不是"分数为零"。
        summary.append({
            "dir": name,
            "clips": len(rows),
            "hits": len(hits),
            "hit_rate": round(len(hits) / len(rows), 3) if rows else None,
            "first_hit_p50_s": round(statistics.median(firsts), 1) if firsts else None,
            "score_p50_of_clips": round(statistics.median(p50s), 2) if p50s else None,
            "judged_clips": len(judged_rows),
            "unjudged_clips": len(rows) - len(judged_rows),
            "px_p50": px_med,
            "elapsed_s": round(time.time() - t0, 1),
        })
        all_rows.extend(rows)

    print("\n=== 汇总 ===")
    print(f"{'组':<16}{'段数':>4}{'命中':>4}{'命中率':>8}{'首警中位':>9}"
          f"{'段中位分':>9}{'可判段':>7}{'补丁p50':>8}")
    for s in summary:
        hr = "—" if s["hit_rate"] is None else f"{s['hit_rate']:.2f}"
        fh = "—" if s["first_hit_p50_s"] is None else f"{s['first_hit_p50_s']:.1f}"
        sp = "—" if s["score_p50_of_clips"] is None else f"{s['score_p50_of_clips']:+.2f}"
        px = "—" if s["px_p50"] is None else str(s["px_p50"])
        print(f"{s['dir']:<16}{s['clips']:>4}{s['hits']:>4}{hr:>8}{fh:>9}{sp:>9}"
              f"{s['judged_clips']:>7}{px:>8}")

    out_csv = Path(a.csv) if a.csv else ROOT / "out" / "bench_video.csv"
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    with out_csv.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["dir", "clip", "frames_sampled", "patches", "judged", "no_face",
                    "hit", "first_hit_s", "score_min", "score_p50", "score_max", "px_p50"])
        for r in all_rows:
            w.writerow([r.get("group", ""), r["clip"], r["frames_sampled"], r["patches"],
                        r["judged"], r["no_face"], int(r["hit"]), r["first_hit_s"],
                        r["score_min"], r["score_p50"], r["score_max"], r["px_p50"]])
    print(f"\n[csv] {out_csv}")

    if a.json:
        p = Path(a.json)
    else:
        p = ROOT / "out" / "bench_video.json"
    p.write_text(json.dumps({"summary": summary, "clips": all_rows}, ensure_ascii=False, indent=1),
                 encoding="utf-8")
    print(f"[json] {p}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
