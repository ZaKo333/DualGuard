#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""抽样与聚合口径的自查实现（对应 设计与开发文档\02-原理与口径\01-检测思路与判定口径.md）。

一件事只做一次，做对：**同一条视频，两边各跑一遍，得到的 p75 应该一样。**

    python tools\\sample_spec.py --video <mp4>
    python tools\\sample_spec.py --dir <目录> --allow-suffix --out <csv>

为什么不用现成的 baseline_run.py：
  baseline_run 是"产品口径"（含退化降权、EMA、批聚合），而评测需要的是
  "原始链路口径"（只到段级 p75）+ 稳定性检查。两者混在一起，就是上次
  同一段视频 0.30 / 0.78 打架的来源。
"""
from __future__ import annotations

import argparse
import base64
import csv
import json
import statistics
import sys
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import cv2  # noqa: E402

from client.facedet import FaceDet  # noqa: E402
from server.core.degradation import estimate as grade_estimate  # noqa: E402

# ---- 口径常量：改这里就是改口径，改之前先改文档 -------------------------
FPS = 4.0
N_FRAMES = 24
BATCH = 8
PAD_RATIO = 0.22
MIN_FACE_SCORE = 0.5
TINY_PX = 90
STABLE_DELTA = 0.10


def read_key() -> str:
    """从 secrets.bat（GBK）里取复核 key；不打印内容。"""
    p = ROOT / "secrets.bat"
    if not p.exists():
        return ""
    txt = p.read_text(encoding="gbk", errors="replace")
    for line in txt.splitlines():
        s = line.strip()
        if s.lower().startswith("set") and "SHENYING_RECHECK_KEY=" in s:
            return s.split("SHENYING_RECHECK_KEY=", 1)[1].strip().strip('"')
    return ""


def open_video(path: Path):
    """中文路径 + 相对路径都要能开：先 resolve 再交 cv2。"""
    cap = cv2.VideoCapture(str(Path(path).resolve()))
    if not cap.isOpened():
        raise RuntimeError(f"打不开视频：{path}")
    fps = cap.get(cv2.CAP_PROP_FPS) or 0.0
    n = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0
    if fps <= 1.0:  # 有些容器报 0 或 1，用总帧数推不出来就按 12 兜底并在结果里标注
        fps = 12.0
    return cap, float(fps), int(n)


def sample_frames(cap, fps: float, n: int, t0: float) -> list[tuple[float, Any]]:
    """等间隔抽 N_FRAMES 帧；不随机，这是可复现的前提。"""
    dur = n / fps if fps > 0 else 0.0
    if dur <= 0:
        return []
    usable = max(0.0, dur - t0 - 0.5)
    if usable <= 0:
        step = 0.0
    else:
        step = usable / max(1, N_FRAMES - 1)
    out = []
    for i in range(N_FRAMES):
        t = t0 + i * step
        if t >= dur:
            break
        cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000.0)
        ok, frame = cap.read()
        if ok and frame is not None:
            out.append((t, frame))
    return out


def face_patch(frame, det: FaceDet):
    """取面积最大的脸，裁 脸+22% 边距（越界 clamp，不补黑边）。"""
    faces = det.detect(frame)
    if not faces:
        return None, 0
    x, y, w, h = max(faces, key=lambda f: f[2] * f[3])[:4]
    fw, fh = int(w), int(h)
    if fw <= 0 or fh <= 0:
        return None, 0
    pad = int(max(fw, fh) * PAD_RATIO)
    H, W = frame.shape[:2]
    x0, y0 = max(0, x - pad), max(0, y - pad)
    x1, y1 = min(W, x + fw + pad), min(H, y + fh + pad)
    patch = frame[y0:y1, x0:x1]
    if patch.size == 0:
        return None, 0
    return patch, min(fw, fh)


def post_batch(patches: list[Any], url: str, key: str) -> list[float]:
    """一次送 8 帧（与线上批大小一致），只取 per_frame。"""
    frames = []
    for p in patches:
        ok, buf = cv2.imencode(".jpg", p, [int(cv2.IMWRITE_JPEG_QUALITY), 90])
        if ok:
            frames.append(base64.b64encode(buf.tobytes()).decode())
    if not frames:
        return []
    body = json.dumps({"frames": frames, "mode": "cascade"}).encode()
    req = urllib.request.Request(
        url.rstrip("/") + "/api/v1/detect/cascade",
        data=body,
        headers={"Content-Type": "application/json", "X-API-Key": key},
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            data = json.loads(r.read().decode())
    except Exception as e:  # 403/500/超时都别静默——上一次就是全 nan 还退出码 0
        raise RuntimeError(f"上游失败：{e}") from e
    stages = (data.get("data") or {}).get("stages") or {}
    heavy = list((stages.get("heavy") or {}).get("per_frame") or [])
    light = list((stages.get("light") or {}).get("per_frame") or [])
    return [float(min(1.0, max(0.0, v))) for v in (heavy or light)]


def pct(vals: list[float], q: float) -> float:
    if not vals:
        return float("nan")
    s = sorted(vals)
    if len(s) == 1:
        return s[0]
    pos = (len(s) - 1) * q
    lo, hi = int(pos), min(int(pos) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


def run_one(path: Path, det: FaceDet, url: str, key: str, t0_extra: float = 0.0) -> dict:
    cap, fps, n = open_video(path)
    try:
        dur = n / fps if fps > 0 else 0.0
        t0 = min(1.0, dur * 0.05) + t0_extra
        frames = sample_frames(cap, fps, n, t0)
    finally:
        cap.release()

    patches, px, grades, tiny = [], [], [], 0
    for _, fr in frames:
        patch, fpx = face_patch(fr, det)
        if patch is None:
            continue
        patches.append(patch)
        px.append(fpx)
        if fpx < TINY_PX:
            tiny += 1
        try:
            g = grade_estimate(patch, fpx)
            grades.append(int(getattr(g, "grade", -1)))
        except Exception:
            grades.append(-1)

    scores: list[float] = []
    for i in range(0, len(patches), BATCH):
        scores.extend(post_batch(patches[i : i + BATCH], url, key))

    hist = {0: 0, 1: 0, 2: 0}
    for g in grades:
        if g in hist:
            hist[g] += 1
    return {
        "video": path.name,
        "duration": round(dur, 2),
        "fps": round(fps, 2),
        "t0": round(t0, 2),
        "frames_sampled": len(frames),
        "faces": len(patches),
        "n_frames_used": len(scores),
        "face_px_median": int(statistics.median(px)) if px else 0,
        "tiny_ratio": round(tiny / max(1, len(px)), 3),
        "grade_hist": json.dumps(hist, ensure_ascii=False),
        "p50": round(pct(scores, 0.50), 4),
        "p75": round(pct(scores, 0.75), 4),
        "p95": round(pct(scores, 0.95), 4),
        "max": round(max(scores), 4) if scores else float("nan"),
        "short": len(frames) < N_FRAMES,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--video")
    ap.add_argument("--dir")
    ap.add_argument("--allow-suffix", action="store_true", help="--dir 时连 .mp4 一起收")
    ap.add_argument("--out")
    ap.add_argument("--url", default="http://127.0.0.1:20091")
    ap.add_argument("--key", default="")
    ap.add_argument("--no-stability", action="store_true", help="跳过第二次抽样（省一半时间）")
    args = ap.parse_args()

    key = args.key or read_key()
    if not key:
        print("[FAIL] 没有 key：请填 --key，或在 secrets.bat 里配 SHENYING_RECHECK_KEY", file=sys.stderr)
        return 2

    targets: list[Path] = []
    if args.video:
        targets = [Path(args.video)]
    elif args.dir:
        pat = "*.mp4" if args.allow_suffix else "*"
        targets = sorted(Path(args.dir).rglob(pat))
    if not targets:
        print("[FAIL] 没找到视频", file=sys.stderr)
        return 2

    det = FaceDet()
    rows = []
    for p in targets:
        try:
            a = run_one(p, det, args.url, key, t0_extra=0.0)
            if args.no_stability:
                a["p75_b"] = a["p75"]
            else:
                b = run_one(p, det, args.url, key, t0_extra=0.5)
                a["p75_b"] = b["p75"]
            delta = abs((a["p75"] or 0) - (a["p75_b"] or 0))
            a["delta"] = round(delta, 4)
            a["stable"] = delta <= STABLE_DELTA
            rows.append(a)
            print(
                f"{p.name:44} px={a['face_px_median']:4} n={a['n_frames_used']:2} "
                f"p75={a['p75']:.3f} p75b={a['p75_b']:.3f} Δ={a['delta']:.3f} "
                f"{'stable' if a['stable'] else 'UNSTABLE'}"
            )
        except Exception as e:
            print(f"{p.name:44} [FAIL] {e}", file=sys.stderr)

    if args.out and rows:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("w", newline="", encoding="utf-8-sig") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        print(f"写出 {out}（{len(rows)} 行）")
    return 0 if rows else 1


if __name__ == "__main__":
    raise SystemExit(main())
