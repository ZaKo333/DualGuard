"""200–300px 档的 719 帧：选"最大框"和选"补丁内确含真脸的框"，结论差多少？

背景（2026-12-05 排查）：
  4.6 这个阈值的余量，是被 p08 一段吃掉的。目视 p08 的 f54 发现：
  检测器的**最大框 215px 框住的是"手 + 下巴/嘴"**，而同一帧里 93px 的真脸框
  低于 160px 闸门、判不了。f66 更直接——163px 的框整块是手，打 +3.70。

所以问题可能不在阈值，在"把哪个框当脸"。这个脚本就量化它：

  规则 A（现状）：取面积最大的框 → 补丁 → 部署链路（384 上限 + JPEG q80）→ 打分
  规则 B（建议）：在所有框里，挑"补丁内能再检出人脸、且补丁内人脸面积最大"的那个
                   → 同一套链路 → 打分

  补丁内检不出脸的框，规则 B 视为不可用（这就是闸门 patch_no_face 的效果）。

输出：鉴真基线测试/结果/验收/probe-choose-box.json / .csv
"""
from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

import numpy as np

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import band_deploy_replay as bdr
import score_generated as sg
from client.facedet import FaceDet

OUT = sg.OUT_DIR
MIN_PATCH = 160
PAD = 0.22


def patch_of(frame: np.ndarray, box) -> np.ndarray:
    x, y, w, h = [int(v) for v in box[:4]]
    pad = int(max(w, h) * PAD)
    y0, y1 = max(0, y - pad), min(frame.shape[0], y + h + pad)
    x0, x1 = max(0, x - pad), min(frame.shape[1], x + w + pad)
    return np.ascontiguousarray(frame[y0:y1, x0:x1])


def inner_face(patch, det: FaceDet):
    """补丁内能检出的人脸（返回最大那张的 (w*h, 短边)）"""
    if min(patch.shape[:2]) < MIN_PATCH:
        return None
    boxes = det.detect(patch) or []
    if not boxes:
        return None
    b = max(boxes, key=lambda z: z[2] * z[3])
    return (float(b[2] * b[3]), int(min(b[2], b[3])))


def score(patch) -> float | None:
    if min(patch.shape[:2]) < MIN_PATCH:
        return None
    return bdr.score_of(bdr.deploy_path(patch))


def rows_by_video() -> dict[str, list[dict]]:
    src = OUT / "band-audit.csv"
    grouped: dict[str, list[dict]] = {}
    with src.open(encoding="utf-8-sig") as fh:
        for r in csv.DictReader(fh):
            grouped.setdefault(r["video"], []).append(r)
    for v in grouped.values():
        v.sort(key=lambda r: int(r["frame"]))
    return grouped


def main() -> int:
    from server.core.face import generated_head

    ok, msg = generated_head.autoload("enforce")
    print(f"[head] {ok} {msg}", flush=True)
    det = FaceDet(score_thr=0.6)
    base = sg.WS / "鉴真基线测试" / "视频"
    records = []

    for video, rows in sorted(rows_by_video().items()):
        vp = next((p for p in base.rglob(video + ".mp4")), None)
        if vp is None:
            print(f"[跳过] 找不到 {video}", flush=True)
            continue
        cap = cv2.VideoCapture(str(vp))
        if not cap.isOpened():
            print(f"[跳过] 打不开 {video}", flush=True)
            continue
        want = {int(r["frame"]): r for r in rows}
        idx = 0
        last = max(want)
        while idx <= last:
            ok = cap.grab()
            if not ok:
                break
            if idx in want:
                ok, frame = cap.retrieve()
                if ok:
                    r = want[idx]
                    boxes = sorted(det.detect(frame) or [], key=lambda b: -b[2] * b[3])
                    rec = {"video": video, "person": r["person"], "frame": idx,
                           "n_boxes": len(boxes), "score_A": None, "score_B": None,
                           "patch_A": 0, "patch_B": 0, "inner_B": 0, "same_box": 0}
                    if boxes:
                        # 规则 A：最大框
                        pa = patch_of(frame, boxes[0])
                        rec["patch_A"] = int(min(pa.shape[:2]))
                        rec["score_A"] = score(pa)

                        # 规则 B：补丁内有人脸、且脸面积最大
                        best = None
                        for b in boxes:
                            pb = patch_of(frame, b)
                            got = inner_face(pb, det)
                            if got is None:
                                continue
                            if best is None or got[0] > best[0]:
                                best = (got[0], got[1], pb, b)
                        if best is not None:
                            rec["inner_B"] = best[1]
                            rec["patch_B"] = int(min(best[2].shape[:2]))
                            rec["score_B"] = score(best[2])
                            rec["same_box"] = int(best[3] is boxes[0])
                            records.append(rec)
                        else:
                            records.append(rec)  # 规则 B 全部不可用
                    else:
                        records.append(rec)
            idx += 1
        cap.release()
        print(f"[{video}] {len(rows)} 帧", flush=True)

    def stat(key):
        v = [r[key] for r in records if r[key] is not None]
        a = np.array(v)
        return {"n": len(a), "p50": round(float(np.median(a)), 2),
                "p95": round(float(np.percentile(a, 95)), 2),
                "max": round(float(a.max()), 2),
                "ge_2": int((a >= 2).sum()), "ge_4.6": int((a >= 4.6).sum())}

    a_ok = [r for r in records if r["score_A"] is not None]
    b_ok = [r for r in records if r["score_B"] is not None]
    res = {
        "n_frames": len(records),
        "rule_A_max_box": stat("score_A"),
        "rule_B_face_box": stat("score_B"),
        "n_B_unavailable": sum(1 for r in records if r["score_B"] is None),
        "changed_box": sum(1 for r in records if not r["same_box"] and r["score_B"] is not None),
        "p08": [{"frame": r["frame"], "A": r["score_A"], "B": r["score_B"],
                 "patch_A": r["patch_A"], "patch_B": r["patch_B"], "inner_B": r["inner_B"]}
                for r in records if r["person"].endswith("p08")],
        "top_A": sorted([r for r in a_ok], key=lambda r: -r["score_A"])[:6],
        "top_B": sorted([r for r in b_ok], key=lambda r: -r["score_B"])[:6],
    }
    (OUT / "probe-choose-box.json").write_text(
        json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    with (OUT / "probe-choose-box.csv").open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(records[0].keys()))
        w.writeheader()
        w.writerows(records)

    print(f"\n[规则A 最大框 ] {res['rule_A_max_box']}")
    print(f"[规则B 脸型框 ] {res['rule_B_face_box']}")
    print(f"B 不可用（补丁内无脸/过小）{res['n_B_unavailable']} 帧，换框 {res['changed_box']} 帧")
    print("A 的 top3:", [(r["person"], r["frame"], r["score_A"]) for r in res["top_A"][:3]])
    print("B 的 top3:", [(r["person"], r["frame"], r["score_B"]) for r in res["top_B"][:3]])
    print("[done] probe-choose-box.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
