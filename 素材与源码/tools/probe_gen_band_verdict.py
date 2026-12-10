# -*- coding: utf-8 -*-
"""生成侧 300 张：按部署链 + 分档阈值（200:4.3 / 300:0.0）算漏报。

只回一个问题：246 条生成样本按 windows 200:4.3 的规则走一遍，漏报几条。
链路与 probe_band_audit.py 完全一致：FaceDet 单尺度 → face_patch（脸+22% 边距）
→ band_deploy_replay.deploy_path（USM 读配置，现为 0 → 384 上限 → JPEG q80）
→ generated_head.analyze。闸门 patch_px>=200 且 lap_var>=120。

输出：鉴真基线测试/结果/验收/gen-band-verdict.json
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

GEN = WS / "_对话与产物" / "模型" / "gen300"
OUT = WS / "鉴真基线测试" / "结果" / "验收" / "gen-band-verdict.json"

BANDS = ((300, 0.0), (200, 4.3))   # 自上而下匹配：patch_px>=300 → 0.0；>=200 → 4.3
GATE_PATCH = 200
GATE_LAP = 120.0


def thr_of(patch_px: int) -> float | None:
    for lo, t in BANDS:
        if patch_px >= lo:
            return t
    return None


def main() -> int:
    ok, why = bdr.generated_head.autoload("enforce")
    print(f"[head] autoload={ok} {why}", flush=True)
    if not ok:
        return 2
    det = FaceDet(score_thr=0.6)
    rows, miss = [], []
    n_face = 0
    for p in sorted(GEN.glob("*.png")):
        buf = np.fromfile(str(p), dtype=np.uint8)
        img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
        if img is None:
            continue
        boxes = det.detect(img) or []
        if not boxes:
            rows.append({"file": p.name, "state": "no_face"})
            continue
        n_face += 1
        x, y, w, h, _c = max(boxes, key=lambda b: b[2] * b[3])
        patch = sg.face_patch(img, (x, y, w, h))
        if patch is None or patch.size == 0:
            rows.append({"file": p.name, "state": "no_face"})
            continue
        h, w = patch.shape[:2]
        patch_px = min(h, w)
        # 闸门用的 lap_var 必须与服务端同一个量：spsl.evidence()（128×128 YCrCb）。
        # 早先误用了 sg.lap_var()（全分辨率 Laplacian 方差），两者量纲完全不同。
        try:
            lap = float(bdr.spsl.evidence(patch).get("lap_var") or 0.0)
        except Exception:  # noqa: BLE001
            lap = 0.0
        thr = thr_of(patch_px)
        if patch_px < GATE_PATCH or lap < GATE_LAP or thr is None:
            rows.append({"file": p.name, "state": "gated", "patch_px": patch_px,
                         "lap_var": round(lap, 1)})
            continue
        sc = bdr.score_of(bdr.deploy_path(patch))
        if sc is None:
            rows.append({"file": p.name, "state": "not_supported",
                         "patch_px": patch_px, "lap_var": round(lap, 1)})
            continue
        state = "hit" if sc >= thr else "miss"
        rows.append({"file": p.name, "state": state, "score": round(float(sc), 4),
                     "thr": thr, "patch_px": patch_px, "lap_var": round(lap, 1)})
        if state == "miss":
            miss.append(rows[-1])

    judgeable = [r for r in rows if r["state"] in ("hit", "miss")]
    scored = sorted([r["score"] for r in judgeable])
    res = {
        "band": {"300": 0.0, "200": 4.3},
        "gate": {"patch_px": GATE_PATCH, "lap_var": GATE_LAP},
        "chain": "FaceDet 单尺度 → face_patch(+22%) → deploy_path(USM=cfg, 384, q80) → analyze",
        "total_images": len(rows),
        "no_face": sum(1 for r in rows if r["state"] == "no_face"),
        "gated": sum(1 for r in rows if r["state"] == "gated"),
        "not_supported": sum(1 for r in rows if r["state"] == "not_supported"),
        "judgeable": len(judgeable),
        "hit": len(judgeable) - len(miss),
        "miss": len(miss),
        "score_min": scored[0] if scored else None,
        "score_p50": scored[len(scored) // 2] if scored else None,
        "score_max": scored[-1] if scored else None,
        "miss_detail": miss,
        "rows": rows,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[face] 检出脸 {n_face}/{len(rows)}", flush=True)
    print(f"[gate] 闸门挡掉 {res['gated']}（patch<{GATE_PATCH} 或 lap<{GATE_LAP:g}）"
          f"，判定头不支持 {res['not_supported']}", flush=True)
    print(f"[judgeable] {res['judgeable']} 条：命中 {res['hit']} / 漏报 {res['miss']}", flush=True)
    print(f"[score] min {res['score_min']} / p50 {res['score_p50']} / max {res['score_max']}", flush=True)
    for r in miss:
        print(f"  [MISS] {r['file']} score={r['score']} thr={r['thr']} patch={r['patch_px']} lap={r['lap_var']}",
              flush=True)
    print(f"[out] {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
