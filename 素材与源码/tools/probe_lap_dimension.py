# -*- coding: utf-8 -*-
"""`lap_var` 两种量纲的换算：同一张补丁，原生尺寸 vs 缩到 224 之后。

用途：1号 要把 gate reason 写成带量纲的形式（`lap_var(native)=74 < 120`），
需要一个"120(native) 相当于多少 224 口径"的换算关系。

样本：真人 L0 每条视频取 6 帧（共 42），生成 40 张（gen300 前 40）。
输出：鉴真基线测试/结果/验收/lap-dimension-map.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
WS = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(WS / "素材与源码"))

import band_deploy_replay as bdr  # noqa: E402
import score_generated as sg  # noqa: E402
from client.facedet import FaceDet  # noqa: E402

L0 = WS / "鉴真基线测试" / "视频" / "v2" / "L0"
GEN = WS / "_对话与产物" / "模型" / "gen300"
OUT = WS / "鉴真基线测试" / "结果" / "验收" / "lap-dimension-map.json"
PER_CLIP = 6
N_GEN = 40


def resize224(patch: np.ndarray) -> np.ndarray:
    h, w = patch.shape[:2]
    if min(h, w) < 224:
        return patch
    s = 224.0 / min(h, w)
    interp = cv2.INTER_AREA if s < 1 else cv2.INTER_CUBIC
    return cv2.resize(patch, (max(224, int(round(w * s))), max(224, int(round(h * s)))),
                      interpolation=interp)


def big_box(img: np.ndarray, det) -> tuple | None:
    boxes = det.detect(img) or []
    if not boxes:
        return None
    x, y, w, h, _c = max(boxes, key=lambda b: b[2] * b[3])
    return (x, y, w, h)


def collect_real(det) -> list[dict]:
    out = []
    for mp4 in sorted(L0.glob("*.mp4")):
        cap = cv2.VideoCapture(str(mp4))
        if not cap.isOpened():
            continue
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if total <= 0:
            cap.release()
            continue
        idxs = [int(total * (i + 1) / (PER_CLIP + 1)) for i in range(PER_CLIP)]
        for fi in idxs:
            cap.set(cv2.CAP_PROP_POS_FRAMES, fi)
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            box = big_box(frame, det)
            if box is None:
                continue
            patch = sg.face_patch(frame, box)
            if patch is None or patch.size == 0:
                continue
            out.append({"kind": "real", "src": mp4.stem, "frame": fi, "patch": patch})
        cap.release()
    return out


def collect_gen(det) -> list[dict]:
    out = []
    for p in sorted(GEN.glob("*.png"))[:N_GEN]:
        buf = np.fromfile(str(p), dtype=np.uint8)
        img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
        if img is None:
            continue
        box = big_box(img, det)
        if box is None:
            continue
        patch = sg.face_patch(img, box)
        if patch is None or patch.size == 0:
            continue
        out.append({"kind": "gen", "src": p.name, "frame": 0, "patch": patch})
    return out


def q(vals: list[float], p: float) -> float:
    a = sorted(vals)
    return a[min(len(a) - 1, int(round(p * (len(a) - 1))))]


def lap_of(patch: np.ndarray) -> float:
    """与服务端闸门同一个量：spsl.evidence() 的 lap_var（128×128 YCrCb）。"""
    clean = np.ascontiguousarray(patch)
    return float(bdr.spsl.evidence(clean).get("lap_var") or 0.0)


def main() -> int:
    det = FaceDet(score_thr=0.6)
    items = collect_real(det) + collect_gen(det)
    rows = []
    for it in items:
        patch = it["patch"]
        h, w = patch.shape[:2]
        px = min(h, w)
        lap_n = lap_of(patch)
        lap_224 = lap_of(resize224(patch))
        rows.append({"kind": it["kind"], "src": it["src"], "frame": it["frame"],
                     "patch_px": px, "lap_native": round(lap_n, 1),
                     "lap_224": round(lap_224, 1),
                     "ratio": round(lap_224 / lap_n, 2) if lap_n > 0 else None})

    def stat(kind: str | None) -> dict:
        sub = [r for r in rows if kind is None or r["kind"] == kind]
        ratios = [r["ratio"] for r in sub if r["ratio"]]
        lapn = [r["lap_native"] for r in sub]
        lap2 = [r["lap_224"] for r in sub]
        return {"n": len(sub), "ratio_p05": q(ratios, 0.05), "ratio_p50": q(ratios, 0.5),
                "ratio_p95": q(ratios, 0.95), "lap_native_p50": q(lapn, 0.5),
                "lap_224_p50": q(lap2, 0.5),
                "native_120_eq_224": round(120.0 * q(ratios, 0.5), 1)}

    res = {"gate_threshold_native": 120,
           "note": "ratio = lap_var(缩到 224 后) / lap_var(原生补丁)；同一张补丁两种量纲",
           "all": stat(None), "real": stat("real"), "gen": stat("gen"), "rows": rows}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")

    for k in ("all", "real", "gen"):
        s = res[k]
        print(f"[{k}] n={s['n']}  ratio p05/p50/p95 = {s['ratio_p05']}/{s['ratio_p50']}/{s['ratio_p95']}"
              f"  lap native p50={s['lap_native_p50']} → 224 p50={s['lap_224_p50']}"
              f"  120(native) ≈ {s['native_120_eq_224']}(224)", flush=True)
    print(f"[out] {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
