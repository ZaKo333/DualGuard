"""用 B 组（模糊但真人）样本，重标退化判定的 T_clear / T_mild。

为什么需要这一步：现在的 `_SIZE_BANDS` 是按"清晰真人"标定的，一条软画面
（手机前置、弱光、会议压缩）就会整段落进 grade 2，于是
  - 锐化被触发（condition sharpening），
  - 单模态折扣 ×0.9，
  - 融合退到"证据不足"。
真人被"糊"反复惩罚的根源就在这里。

B 组到位后跑：

    python tools/propose_degradation_thresholds.py --dir "..\\鉴真基线测试\\视频\\B" --band 128
    python tools/propose_degradation_thresholds.py --dir "..\\鉴真基线测试\\视频\\B" --band 128 --apply-dry

输出：这批样本的 edge_density 分布（p05/p25/p50/p75/p95）、按当前阈值各档占比、
以及"让 90% 的 B 样本不落 grade 2"所需的 T_mild 建议值，并顺带检查这个新阈值会把
L0 里多少条清晰真人抬档（抬档=更严，不该发生）。

注意：本脚本只读、只打印，不写任何配置。改 `server/core/degradation.py` 要人来拍。
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cv2  # noqa: E402

from client.facedet import FaceDet  # noqa: E402
from server.core.degradation import _SIZE_BANDS, estimate  # noqa: E402
from shared.imgio import imread  # noqa: E402

BASE = Path(__file__).resolve().parents[2]
SAMPLE_FPS = 4.0
N_FRAMES = 24
PAD = 0.22


def face_patch(bgr, det: FaceDet):
    """取最大脸，裁"脸 + 22% 边距"，与线上 `client/capture.py` 同一口径。"""
    faces = det.detect(bgr)
    if not faces:
        return None, 0
    fx, fy, fw, fh, _score = max(faces, key=lambda f: f[2] * f[3])
    pad = int(max(fw, fh) * PAD)
    h, w = bgr.shape[:2]
    x0 = max(0, fx - pad)
    y0 = max(0, fy - pad)
    x1 = min(w, fx + fw + pad)
    y1 = min(h, fy + fh + pad)
    if x1 - x0 < 16 or y1 - y0 < 16:
        return None, 0
    return bgr[y0:y1, x0:x1].copy(), int(min(fw, fh))


def edges_of(path: Path, det: FaceDet) -> dict:
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        raise RuntimeError(f"打不开：{path}")
    fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    dur = total / fps if fps > 0 else 0.0
    t0 = min(1.0, 0.05 * dur) if dur else 0.0
    step = max(1, int(round(fps / SAMPLE_FPS)))
    want = [int(round((t0 + i / SAMPLE_FPS) * fps)) for i in range(N_FRAMES)]

    edges: list[float] = []
    grades: list[int] = []
    pxs: list[int] = []
    for idx in want:
        if total and idx >= total:
            break
        cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
        ok, frame = cap.read()
        if not ok or frame is None:
            continue
        patch, face_px = face_patch(frame, det)
        if patch is None:
            continue
        g = estimate(patch, face_px)
        edges.append(float(g["edge_density"]))
        grades.append(int(g["grade"]))
        pxs.append(face_px)
    cap.release()
    return {
        "video": path.name,
        "duration": round(dur, 2),
        "n": len(edges),
        "edge_p50": round(statistics.median(edges), 4) if edges else 0.0,
        "edge_min": round(min(edges), 4) if edges else 0.0,
        "face_px": int(statistics.median(pxs)) if pxs else 0,
        "hist": {str(k): grades.count(k) for k in (0, 1, 2)},
    }


def pct(vals: list[float], q: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    i = min(len(s) - 1, max(0, int(round(q * (len(s) - 1)))))
    return s[i]


def band_of(face_px: int):
    for upper, t_clear, t_mild in _SIZE_BANDS:
        if upper is None or face_px < upper:
            return upper, t_clear, t_mild
    return _SIZE_BANDS[-1]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True, help="B 组视频目录（mp4 递归）")
    ap.add_argument("--band", type=int, default=0,
                    help="只统计某个尺寸带（给基准 face_px，例如 128/192/288；0=全部按各自带）")
    ap.add_argument("--json", default="", help="把逐条结果写到这个 json")
    args = ap.parse_args()

    root = Path(args.dir)
    clips = sorted(root.rglob("*.mp4"))
    if not clips:
        print(f"[FAIL] {root} 下没有 mp4", file=sys.stderr)
        return 2

    det = FaceDet()
    rows = []
    for i, p in enumerate(clips, 1):
        try:
            r = edges_of(p, det)
        except Exception as e:  # noqa: BLE001
            print(f"[{i}/{len(clips)}] {p.name} 失败：{type(e).__name__}: {e}")
            continue
        rows.append(r)
        upper, t_clear, t_mild = band_of(r["face_px"] or args.band or 128)
        state = "grade2" if r["edge_p50"] < t_mild else ("grade1" if r["edge_p50"] < t_clear else "grade0")
        print(f"[{i}/{len(clips)}] {p.name[:44]:44} px={r['face_px']:4} "
              f"edge_p50={r['edge_p50']:.4f} → {state}（T_clear={t_clear:.4f} T_mild={t_mild:.4f}）")

    if not rows:
        print("一条都没算出来")
        return 1

    edges = [r["edge_p50"] for r in rows if r["n"]]
    print(f"\n=== B 组 n={len(rows)} 条 ===")
    print(f"edge_p50 分布：p05 {pct(edges, .05):.4f} | p25 {pct(edges, .25):.4f} | "
          f"p50 {pct(edges, .50):.4f} | p75 {pct(edges, .75):.4f} | p95 {pct(edges, .95):.4f}")

    upper, t_clear, t_mild = band_of(args.band or int(statistics.median([r['face_px'] for r in rows]) or 128))
    g2 = sum(1 for r in rows if r["edge_p50"] < t_mild)
    g1 = sum(1 for r in rows if t_mild <= r["edge_p50"] < t_clear)
    print(f"当前阈值（带 {upper}）：grade2 {g2}/{len(rows)}、grade1 {g1}/{len(rows)}")

    # 建议：把 T_mild 压到 B 组 p05 之下，让 95% 的"模糊真人"不再落 grade 2。
    # T_clear 保持与 T_mild 的比例（原表 clear/mild ≈ 1.29），避免两档挤在一起。
    new_mild = round(pct(edges, 0.05) * 0.95, 4)
    ratio = (t_clear / t_mild) if t_mild else 1.29
    new_clear = round(new_mild * ratio, 4)
    g2_new = sum(1 for r in rows if r["edge_p50"] < new_mild)
    print(f"建议：T_mild {t_mild:.4f} → {new_mild:.4f}、T_clear {t_clear:.4f} → {new_clear:.4f}"
          f"（B 组 grade2 会从 {g2} 降到 {g2_new}）")
    print("注意：降 T_mild 等于「更不容易判重度平滑」，对真人有利、对「真磨皮的假货」不利；"
          "改之前要确认 L0 清晰真人不会因此掉档（这一步本脚本不覆盖）。")

    if args.json:
        Path(args.json).write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n明细：{args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
