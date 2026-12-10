# -*- coding: utf-8 -*-
"""对 R1（对着屏幕拍）与 L0（真人直拍）跑同一套 L2 判据，看哪条真的能分。

对每条片子逐帧：FaceDet 裁"脸+22%" → ① 眨眼（shared.blink，眼中心由关键点给）
→ ② SPSL 四量的 P1 相对真人基线的 z 值 → ③ 平坦区高频 hfr（recapture 那条线）。
输出每条一行，方便直接对比"真人 vs 拍屏"。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from client.facedet import FaceDet  # noqa: E402
from server.core import recapture, spsl  # noqa: E402
from shared.blink import BlinkTracker, eye_energy  # noqa: E402
from tools.probe_screen_vs_digital import face_patch  # noqa: E402

BASE = json.loads((ROOT / "configs" / "spsl_baseline.json").read_text(encoding="utf-8"))
VID = ROOT.parent / "鉴真基线测试" / "视频"


def z_of(name: str, v: float) -> float:
    idx = BASE["features"].index(name)
    m = BASE["mean"][idx]
    s = max(1e-9, BASE["std"][idx])
    return (v - m) / s


def run_clip(path: Path, fps: float = 4.0) -> dict | None:
    det = FaceDet()
    cap = cv2.VideoCapture(str(path))
    src = cap.get(cv2.CAP_PROP_FPS) or 25.0
    step = max(1, int(round(src / fps)))
    tr = BlinkTracker(fps=fps, window_s=30.0)
    p1s, hfrs, eyes_ok = [], [], 0
    i = 0
    while True:
        ok, fr = cap.read()
        if not ok:
            break
        if i % step == 0:
            got = det.detect_ex(fr)
            strong = [d for d in got if float(d.get("score") or 0) >= 0.65]
            if strong:
                big = max(strong, key=lambda d: d["box"][2] * d["box"][3])
                patch = face_patch(fr, det)
                if patch is not None:
                    eyes = big.get("eyes")
                    tr.push(eye_energy(cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY),
                                       eyes, tuple(big["box"])) if eyes else float("nan"))
                    eyes_ok += 1 if eyes else 0
                    feat = spsl.features(patch)
                    if feat:
                        p1s.append(feat["P1_hf_lf"])
                    hfrs.append(recapture.flat_hf_ratio(patch))
        i += 1
    cap.release()
    if not p1s:
        return None
    st = tr.state()
    return {
        "name": path.stem,
        "frames": len(p1s),
        "eyes": eyes_ok,
        "blink": st["count"],
        "state": st["state"],
        "cover": st.get("cover"),
        "p1_med": float(np.median(p1s)),
        "p1_z": z_of("P1_hf_lf", float(np.median(p1s))),
        "hfr": float(np.median(hfrs)) if hfrs else float("nan"),
    }


def main() -> int:
    rows = []
    only = sys.argv[1] if len(sys.argv) > 1 else ""      # 传 R1 / L0 可只跑一边
    for label, folder in (("R1 拍屏", VID / "R1"), ("L0 真人", VID / "L0")):
        if only and only.upper() not in label.upper():
            continue
        for p in sorted(folder.glob("*.mp4")):
            r = run_clip(p)
            if r:
                r["label"] = label
                rows.append(r)
    print(f"{'样本':<34}{'类':<6}{'帧':>4}{'眼':>4}{'眨眼':>5}{'状态':>9}"
          f"{'cover':>7}{'P1中位':>9}{'z(P1)':>7}{'hfr':>8}")
    for r in sorted(rows, key=lambda x: (x["label"], -(x["hfr"] or 0))):
        print(f"{r['name'][:33]:<34}{r['label']:<6}{r['frames']:>4}{r['eyes']:>4}"
              f"{r['blink']:>5}{r['state']:>9}{(r['cover'] or 0):>7.2f}"
              f"{r['p1_med']:>9.4f}{r['p1_z']:>7.2f}{r['hfr']:>8.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
