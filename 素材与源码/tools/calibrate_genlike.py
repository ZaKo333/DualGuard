"""量 chan_hf / P1_hf_lf / lap_var 在真人素材上的分布，用来定「整脸生成」轴的阈值。

为什么要单独标定：这三量都是**清晰度敏感**的，全在同一台机器、同一条会议链路上
取，才有可比性。之前用别的机器/别的素材算出来的分位点，搬过来必然错。

输出：`素材与源码\configs\genlike_baseline.json`
用法：python tools/calibrate_genlike.py
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

from client.facedet import FaceDet  # noqa: E402
from server.core import spsl  # noqa: E402
from tools.probe_fake_dist import face_patch  # noqa: E402

WS = ROOT.parent
VIDEO = WS / "鉴真基线测试" / "视频"
OUT = ROOT / "configs" / "genlike_baseline.json"


def collect(dirs: list[Path], per_clip: int = 12) -> dict[str, list[float]]:
    import cv2

    det = FaceDet()
    acc: dict[str, list[float]] = {"P1_hf_lf": [], "chan_hf": [], "hf_ratio": [], "lap_var": []}
    n_clip = 0
    for d in dirs:
        for p in sorted(d.glob("*.mp4")):
            cap = cv2.VideoCapture(str(p))
            total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            if total <= 0:
                cap.release()
                continue
            got = 0
            for i in np.linspace(int(total * 0.15), int(total * 0.85), per_clip * 3).astype(int):
                cap.set(cv2.CAP_PROP_POS_FRAMES, int(i))
                ok, img = cap.read()
                if not ok:
                    continue
                best = None
                for x, y, w, h, s in det.detect(img):
                    if best is None or w * h > best[2] * best[3]:
                        best = (x, y, w, h, s)
                if not best:
                    continue
                patch = face_patch(img, best)
                if patch is None:
                    continue
                ev = spsl.evidence(patch)
                # P1_hf_lf 在 features() 里，不在 evidence() 里——两个 dict 合并，
                # 少算一次 FFT（features 内部会自己再 prep 一次，代价可接受）。
                ev = {**ev, **{k: v for k, v in spsl.features(patch).items() if k == "P1_hf_lf"}}
                for k in acc:
                    v = ev.get(k)
                    if v is not None and np.isfinite(v):
                        acc[k].append(float(v))
                got += 1
                if got >= per_clip:
                    break
            cap.release()
            n_clip += 1
    print(f"扫了 {n_clip} 条片子，样本 {len(acc['chan_hf'])} 帧")
    return acc


def pct(xs: list[float], q: float) -> float:
    return float(np.percentile(xs, q)) if xs else float("nan")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dirs", default=str(VIDEO / "L0") + "," + str(VIDEO / "B"))
    args = ap.parse_args()
    dirs = [Path(x) for x in args.dirs.split(",") if x.strip()]

    acc = collect(dirs)
    if not acc["chan_hf"]:
        print("[失败] 没采到样本")
        return 1

    out = {
        "note": "真人基线（本机、会议链路）。整脸生成轴的判据只用分位点，不做训练。",
        "n_frames": len(acc["chan_hf"]),
        "features": {
            k: {"mean": round(float(np.mean(v)), 4),
                "p05": round(pct(v, 5), 4), "p50": round(pct(v, 50), 4),
                "p95": round(pct(v, 95), 4), "max": round(max(v), 4)}
            for k, v in acc.items()
        },
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(out["features"], ensure_ascii=False, indent=2))
    print(f"\n已写 {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
