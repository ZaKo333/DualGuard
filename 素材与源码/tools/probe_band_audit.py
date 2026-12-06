"""200–300px 档的"离群人"排查：谁把这一档的上限顶上去的，为什么。

两个目的：
1. **跟着今天的客户端改动重算一遍**：1号 把 `configs/client.yaml` 的 `face_sharpen 0.8 → 0.0` 了，
   部署链路里那一步 USM 没有了。之前 4.6 是"USM + 384 + q80"标出来的（max +4.19），
   锐化一关，同一批帧的分数会往下走——这档余量到底变宽还是变窄，得重新算。
2. **给 p08 这类离群人出一张排查表**：把顶到 +2 以上的帧全部拉出来，连同 patch/lap_var/人脸尺寸
   存成图，看清楚"什么样的画面 + 什么机位"会被这个头读成生成，供 1号 做短时记忆方案时对照。

产物：
  鉴真基线测试\\结果\\验收\\band-audit.csv
  鉴真基线测试\\结果\\验收\\band-audit-top\\<video>_f<frame>.png
  鉴真基线测试\\结果\\验收\\band-audit-top.png   （拼版，最多 12 张）
"""
from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import band_deploy_replay as bdr  # noqa: E402
import score_generated as sg  # noqa: E402
from server.core.face import generated_head  # noqa: E402

OUT = sg.OUT_DIR
TOP_DIR = OUT / "band-audit-top"
BAND = (200, 300)
FPS = 2.0
TOP_SCORE = 2.0


def person_of(stem: str) -> str:
    """L0-real--08_halfbody-p08 → p08；B-real--01_soft1-b01 → b01。"""
    tail = stem.rsplit("-", 1)[-1]
    return tail[1:] if tail and tail[0].isalpha() else tail


def main() -> int:
    generated_head.autoload("enforce")
    det = bdr.FaceDet(score_thr=0.6) if hasattr(bdr, "FaceDet") else None
    if det is None:  # 兼容不同导入方式
        from client.facedet import FaceDet as _FD
        det = _FD(score_thr=0.6)

    rows: list[dict] = []
    for vp in bdr.videos():
        cap = cv2.VideoCapture(str(vp.resolve()))
        if not cap.isOpened():
            continue
        fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
        step = max(1, int(round(fps / FPS)))
        idx = 0
        hit = 0
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            if idx % step:
                idx += 1
                continue
            idx += 1
            boxes = det.detect(frame) or []
            if not boxes:
                continue
            x, y, w, h, _c = max(boxes, key=lambda b: b[2] * b[3])
            pad = int(max(w, h) * 0.22)
            x0, y0 = max(0, x - pad), max(0, y - pad)
            x1, y1 = min(frame.shape[1], x + w + pad), min(frame.shape[0], y + h + pad)
            patch = np.ascontiguousarray(frame[y0:y1, x0:x1])
            px = int(min(patch.shape[:2]))
            if not (BAND[0] <= px < BAND[1]):
                continue

            # 今天起客户端不锐化（face_sharpen 0.0），部署链路 = 384 上限 + JPEG q80
            deploy = bdr.deploy_path(patch)
            rows.append({
                "video": vp.stem,
                "person": person_of(vp.stem),
                "frame": idx - 1,
                "face_short": int(min(w, h)),
                "patch_px": px,
                "lap_var": round(float(bdr.spsl.evidence(patch).get("lap_var") or 0.0), 1),
                "score_native": bdr.score_of(patch),
                "score_deploy_nousm": bdr.score_of(deploy),
            })
            hit += 1
        cap.release()
        print(f"{vp.name}: {hit} 帧", flush=True)

    out = OUT / "band-audit.csv"
    cols = ["video", "person", "frame", "face_short", "patch_px", "lap_var",
            "score_native", "score_deploy_nousm"]
    with out.open("w", newline="", encoding="utf-8-sig") as f:
        wr = csv.DictWriter(f, fieldnames=cols)
        wr.writeheader()
        wr.writerows(rows)

    def stat(key: str):
        v = np.array([r[key] for r in rows if r[key] is not None])
        if len(v) == 0:
            return {}
        return {"n": int(len(v)), "p50": round(float(np.median(v)), 2),
                "p95": round(float(np.percentile(v, 95)), 2),
                "p99": round(float(np.percentile(v, 99)), 2),
                "max": round(float(v.max()), 2),
                "ge_2": int((v >= 2.0).sum()), "ge_4_6": int((v >= 4.6).sum())}

    per_person = {}
    for p in sorted({r["person"] for r in rows}):
        sub = [r for r in rows if r["person"] == p]
        v = np.array([r["score_deploy_nousm"] for r in sub if r["score_deploy_nousm"] is not None])
        if len(v):
            per_person[p] = {"n": int(len(v)), "p50": round(float(np.median(v)), 2),
                             "max": round(float(v.max()), 2)}

    tops = sorted([r for r in rows if (r["score_deploy_nousm"] or -99) >= TOP_SCORE],
                  key=lambda r: r["score_deploy_nousm"], reverse=True)
    TOP_DIR.mkdir(parents=True, exist_ok=True)
    thumbs = []
    for r in tops[:12]:
        cap = cv2.VideoCapture(str((bdr.ROOT / "鉴真基线测试" / "视频" / "L0" / (r["video"] + ".mp4"))))
        if not cap.isOpened():
            continue
        cap.set(cv2.CAP_PROP_POS_FRAMES, r["frame"])
        ok, frame = cap.read()
        cap.release()
        if not ok:
            continue
        boxes = det.detect(frame) or []
        if not boxes:
            continue
        x, y, w, h, _c = max(boxes, key=lambda b: b[2] * b[3])
        pad = int(max(w, h) * 0.22)
        x0, y0 = max(0, x - pad), max(0, y - pad)
        x1, y1 = min(frame.shape[1], x + w + pad), min(frame.shape[0], y + h + pad)
        patch = np.ascontiguousarray(frame[y0:y1, x0:x1])
        vis = cv2.resize(patch, (240, 240), interpolation=cv2.INTER_AREA)
        cv2.putText(vis, f"{r['person']} f{r['frame']} {r['score_deploy_nousm']:+.2f}",
                    (4, 16), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (0, 255, 255), 1, cv2.LINE_AA)
        cv2.putText(vis, f"{r['patch_px']}px lap{r['lap_var']:.0f}",
                    (4, 32), cv2.FONT_HERSHEY_SIMPLEX, 0.38, (0, 255, 255), 1, cv2.LINE_AA)
        fn = TOP_DIR / f"{r['video']}_f{r['frame']}.png"
        ok2, buf = cv2.imencode(".png", vis)
        if ok2:
            buf.tofile(str(fn))
        thumbs.append(vis)

    if thumbs:
        while len(thumbs) % 6:
            thumbs.append(np.zeros_like(thumbs[0]))
        sheets = [np.hstack(thumbs[i:i + 6]) for i in range(0, len(thumbs), 6)]
        sheet = np.vstack(sheets)
        ok3, buf3 = cv2.imencode(".png", sheet)
        if ok3:
            buf3.tofile(str(OUT / "band-audit-top.png"))

    res = {"band": BAND, "score_of": "deploy without USM（今天起 client face_sharpen=0.0）",
           "native": stat("score_native"), "deploy_nousm": stat("score_deploy_nousm"),
           "per_person": per_person, "top": tops[:12]}
    (OUT / "band-audit.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")

    for k in ("native", "deploy_nousm"):
        s = res[k]
        print(f"{k:14s} n={s['n']} p50 {s['p50']:+.2f} p95 {s['p95']:+.2f} "
              f"p99 {s['p99']:+.2f} max {s['max']:+.2f} ≥2 {s['ge_2']} ≥4.6 {s['ge_4_6']}", flush=True)
    print("按人（deploy 无锐化）：", flush=True)
    for p, v in per_person.items():
        print(f"  {p:5s} n={v['n']:3d} p50 {v['p50']:+.2f} max {v['max']:+.2f}", flush=True)
    print(f"[done] {out}  tops={len(tops)}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
