# -*- coding: utf-8 -*-
"""RHAI_HEAVY_THRESHOLD 对照实验（0.90 出厂 vs 0.942 更保守）。

背景：v2.1 的 `config.py` 注释给了他们自己的标定表（整帧输入、按帧均值）：
  0.90  → 真人误判 0.7% / 伪造检出 76%
  0.85  → 1.3% / 85%
  0.942 → 0% / 50%
但这张表是在**整帧**上量的；我们是"人脸 + 22% 边距"的补丁，域不同、数字不能搬。
所以自己量一遍：同一批样本、只换一个环境变量，看检出与误报怎么动。

口径与线上一致：每段 8 帧、原生分辨率、JPEG q90，`p75` 作为该段的分数。

用法：
  python tools\\ab_heavy_threshold.py --arm 0.90  --out ..\\鉴真基线测试\\结果\\ab_heavy_090.csv
  （把 secrets.bat 的 RHAI_HEAVY_THRESHOLD 改成 0.942，重启服务）
  python tools\\ab_heavy_threshold.py --arm 0.942 --out ..\\鉴真基线测试\\结果\\ab_heavy_942.csv
  python tools\\ab_heavy_threshold.py --compare <a.csv> <b.csv>
"""

from __future__ import annotations

import argparse
import csv
import sys
import time
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from client.facedet import FaceDet                      # noqa: E402
from probe_fake_dist import face_patch, per_frame, post, read_key  # noqa: E402

BASE = ROOT.parent / "鉴真基线测试"
FAKE_DIR = BASE / "视频" / "AI视频"
REAL_DIR = BASE / "视频" / "L0"
VOICE_ONLY = {"E_只换声", "RF"}
ENTER_P = 0.70        # 现网阈值，判定口径固定，只比较上游
PER_TOOL = 3          # 每个工具取几条（够看方向，别把实验跑成 40 分钟）
FRAMES = 8
URL = "http://127.0.0.1:20091/api/v1/detect/cascade"


def real_clips() -> list[Path]:
    return sorted(p for p in REAL_DIR.glob("*.mp4"))


def fake_clips() -> list[Path]:
    by_tool: dict[str, list[Path]] = {}
    for p in sorted(FAKE_DIR.rglob("*.mp4")):
        tool = p.parent.name if p.parent.name != "AI视频" else p.stem.split("_")[0]
        if tool in VOICE_ONLY:
            continue
        by_tool.setdefault(tool, []).append(p)
    out: list[Path] = []
    for tool in sorted(by_tool):
        out.extend(by_tool[tool][:PER_TOOL])
    return out


def score(path: Path, det: FaceDet, key: str) -> dict | None:
    cap = cv2.VideoCapture(str(path))
    fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    step = max(1, int(round(fps / 2.0)))
    frames, idx = [], 0
    while len(frames) < FRAMES:
        ok, img = cap.read()
        if not ok:
            break
        if idx % step == 0:
            faces = det.detect(img)
            if faces:
                big = max(faces, key=lambda b: b[2] * b[3])
                patch = face_patch(img, big)
                if patch is not None:
                    frames.append((patch, min(big[2], big[3])))
        idx += 1
    cap.release()
    if not frames:
        return None
    t0 = time.time()
    try:
        resp = post(URL, key, [f for f, _ in frames])
    except Exception as e:                                  # noqa: BLE001
        print(f"  [fail] {path.name}: {type(e).__name__} {e}")
        return None
    ms = (time.time() - t0) * 1000.0
    vals = per_frame(resp)
    if not vals:
        return None
    arr = np.array(vals, dtype=float)
    return {
        "file": path.name,
        "face_px": int(np.median([f for _, f in frames])),
        "frames": len(arr),
        "p50": round(float(np.percentile(arr, 50)), 4),
        "p75": round(float(np.percentile(arr, 75)), 4),
        "ms": int(ms),
    }


def run(arm: str, out: Path) -> int:
    key = read_key()
    if not key:
        print("[FAIL] secrets.bat 里没有 SHENYING_RECHECK_KEY")
        return 2
    det = FaceDet()
    rows = []
    for kind, clips in (("real", real_clips()), ("fake", fake_clips())):
        for p in clips:
            r = score(p, det, key)
            if r is None:
                print(f"  [skip] {kind} {p.name}")
                continue
            r["arm"] = arm
            r["kind"] = kind
            r["tool"] = p.parent.name
            rows.append(r)
            print(f"  {kind:<4} {p.name:<34} face={r['face_px']:>4}px "
                  f"p75={r['p75']:.3f} {r['ms']:>5}ms")
    if not rows:
        print("[FAIL] 一条都没跑出来")
        return 3
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    summary(rows, arm)
    print(f"\n[ok] {len(rows)} 条 → {out}")
    return 0


def summary(rows: list[dict], arm: str) -> None:
    fake = [r["p75"] for r in rows if r["kind"] == "fake"]
    real = [r["p75"] for r in rows if r["kind"] == "real"]
    ms = [r["ms"] for r in rows]
    if fake:
        hit = sum(1 for v in fake if v > ENTER_P)
        print(f"\n[{arm}] 假 {len(fake)} 条 → 在 {ENTER_P} 上命中 {hit}（{hit/len(fake):.1%}）"
              f"  p75 中位 {np.median(fake):.3f}")
    if real:
        fa = sum(1 for v in real if v > ENTER_P)
        print(f"[{arm}] 真 {len(real)} 条 → 在 {ENTER_P} 上误报 {fa}（{fa/len(real):.1%}）"
              f"  p75 中位 {np.median(real):.3f} 最高 {max(real):.3f}")
    if ms:
        print(f"[{arm}] 单次调用耗时 中位 {int(np.median(ms))}ms 最大 {max(ms)}ms")


def compare(a: Path, b: Path) -> int:
    def load(p: Path) -> dict[str, dict]:
        with p.open(encoding="utf-8-sig") as f:
            return {r["file"]: r for r in csv.DictReader(f)}

    da, db = load(a), load(b)
    common = sorted(set(da) & set(db))
    print(f"共 {len(common)} 条可比（{a.name} vs {b.name}）\n")
    print(f"{'file':<34}{'kind':<6}{'A p75':>8}{'B p75':>8}{'Δ':>8}  {'A ms':>6}{'B ms':>6}")
    worse = better = 0
    for name in common:
        pa, pb = float(da[name]["p75"]), float(db[name]["p75"])
        d = pb - pa
        flag = ""
        if da[name]["kind"] == "fake" and pa > ENTER_P >= pb:
            flag, worse = "  ← 掉出阈值", worse + 1
        if da[name]["kind"] == "real" and pa <= ENTER_P < pb:
            flag, worse = "  ← 新增误报", worse + 1
        print(f"{name[:32]:<34}{da[name]['kind']:<6}{pa:>8.3f}{pb:>8.3f}{d:>+8.3f}  "
              f"{da[name]['ms']:>6}{db[name]['ms']:>6}{flag}")
    for tag, d in (("fake", [float(da[n]["p75"]) for n in common if da[n]["kind"] == "fake"]),
                   ("real", [float(da[n]["p75"]) for n in common if da[n]["kind"] == "real"])):
        if not d:
            continue
        hit_a = sum(1 for v in d if v > ENTER_P)
        print(f"\n{tag}: n={len(d)} 均值 {np.mean(d):.3f}")
    print(f"\n变化幅度：假样本 p75 平均 {np.mean([float(db[n]['p75']) - float(da[n]['p75']) for n in common if da[n]['kind'] == 'fake']):+.4f}"
          f"；真人 p75 平均 {np.mean([float(db[n]['p75']) - float(da[n]['p75']) for n in common if da[n]['kind'] == 'real']):+.4f}"
          if any(da[n]["kind"] == "real" for n in common) else "")
    print(f"总耗时 中位 A={int(np.median([int(da[n]['ms']) for n in common]))}ms "
          f"B={int(np.median([int(db[n]['ms']) for n in common]))}ms")
    print(f"越界样本（掉出/新增）{worse} 条")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--arm", default="")
    ap.add_argument("--out", default="")
    ap.add_argument("--compare", nargs=2, default=None)
    args = ap.parse_args()
    if args.compare:
        return compare(Path(args.compare[0]), Path(args.compare[1]))
    if not args.arm or not args.out:
        ap.error("要么给 --arm/--out，要么给 --compare a.csv b.csv")
    return run(args.arm, Path(args.out))


if __name__ == "__main__":
    raise SystemExit(main())
