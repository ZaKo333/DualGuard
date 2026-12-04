"""收集"真机链路上的真人帧"给 3 号重标生成人脸阈值。

背景（信箱 2026-12-03 18:05 / 19:25）：3 号 的判定头在我们这 7 个人身上分数中位 −9.41，
比 LFW 真人（+4.49）、FairFace（+4 附近）低 13 分，导致固定阈值 7.40 在这台机器上
可能误报。他要 ≥200 条「真实上行链路帧」的 `score + patch_px + lap_var` 来按机器重标。

数据源选 L0 那 7 条会议实录（本人录的、走的就是我们这条 WGC + 会议 + JPEG q80 的链），
而不是现场抓屏：可复现、可回溯、每帧都能对上人和片段。

用法：
    python tools/collect_generated_frames.py --per-clip 30
    python tools/collect_generated_frames.py --per-clip 30 --out ..\鉴真基线测试\结果\真机帧-真人200条.csv
"""
from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))                      # 直接跑脚本时 sys.path[0] 是 tools/

import cv2                                          # noqa: E402
import numpy as np                                  # noqa: E402

from client.facedet import FaceDet, ascii_model_path, model_path  # noqa: E402
from probe_fake_dist import face_patch               # noqa: E402  （同目录脚本）
from server.core import spsl                         # noqa: E402
from server.core.face import generated_head as gh    # noqa: E402

BASE = ROOT.parent / "鉴真基线测试"
VIDEO_L0 = BASE / "视频" / "L0"
DEFAULT_OUT = BASE / "结果" / "真机帧-真人200条.csv"


def person_of(path: Path) -> str:
    """L0-real--03_office-p03.mp4 → p03。"""
    stem = path.stem
    return stem.rsplit("-", 1)[-1]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=str(VIDEO_L0))
    ap.add_argument("--glob", default="L0-real--*_office-p*.mp4",
                    help="默认取「清晰源片」，不含 _soft1/2/3 派生")
    ap.add_argument("--per-clip", type=int, default=30)
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    args = ap.parse_args()

    ok, what = gh.autoload("dry-run")
    print(f"[generated] autoload → {ok} | {what}")
    if not ok:
        print("判定头加载失败，先看 generated_scorer.available() 的说明")
        return 2

    clips = sorted(Path(args.dir).glob(args.glob))
    if not clips:
        print(f"[FAIL] {args.dir} 下没有匹配 {args.glob} 的文件")
        return 2

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    rows: list[dict] = []
    det = FaceDet()          # 模型路径由 FaceDet 内部解析（含中文路径转 ASCII 那一步）

    for clip in clips:
        cap = cv2.VideoCapture(str(clip))
        if not cap.isOpened():
            print(f"[skip] 打不开 {clip.name}")
            continue
        n_frame = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 0
        fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
        if n_frame <= 0:
            print(f"[skip] {clip.name} 读不到帧数")
            cap.release()
            continue
        # 均匀取 --per-clip 帧，避开片头片尾各 5%
        lo, hi = int(n_frame * 0.05), int(n_frame * 0.95)
        want = max(1, args.per_clip)
        picks = np.linspace(lo, hi, want).astype(int)
        person = person_of(clip)
        got = 0
        for idx in picks:
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(idx))
            okf, bgr = cap.read()
            if not okf or bgr is None:
                continue
            faces = det.detect(bgr)
            if not faces:
                continue
            x, y, w, h, _score = max(faces, key=lambda f: f[2] * f[3])
            patch = face_patch(bgr, (x, y, w, h, _score))      # 这个 helper 收单个 box 元组
            if patch is None:
                continue
            ev = spsl.evidence(patch)
            res = gh.analyze(patch)
            rows.append({
                "person": person,
                "file": clip.name,
                "t_s": round(float(idx) / float(fps), 3),
                "patch_px": int(min(patch.shape[0], patch.shape[1])),
                "score": "" if res.get("score") is None else round(float(res["score"]), 4),
                "state": res.get("state"),
                "lap_var": round(float(ev.get("lap_var") or 0.0), 1),
                "chan_hf": round(float(ev.get("chan_hf") or 0.0), 4),
                "hf_ratio": round(float(ev.get("hf_ratio") or 0.0), 4),
            })
            got += 1
        cap.release()
        print(f"  {clip.name:36s} {person}  收 {got} 帧")

    if not rows:
        print("[FAIL] 一条也没收到")
        return 1

    with out.open("w", newline="", encoding="utf-8") as fh:
        wr = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        wr.writeheader()
        wr.writerows(rows)

    scores = [float(r["score"]) for r in rows if r["score"] != ""]
    px = [int(r["patch_px"]) for r in rows]
    print()
    print(f"写入 {out}")
    print(f"  样本 {len(rows)} 条 / {len({r['person'] for r in rows})} 人")
    if scores:
        arr = np.array(scores, dtype=float)
        print(f"  score  p5 {np.percentile(arr, 5):.2f} / 中位 {np.median(arr):.2f} "
              f"/ p95 {np.percentile(arr, 95):.2f} / max {arr.max():.2f}")
        print(f"  ≥7.40 的 {int((arr >= 7.40).sum())} 条（阈值 7.40 下的误报数）")
    print(f"  patch_px 中位 {int(np.median(px))}（{min(px)}~{max(px)}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
