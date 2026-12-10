"""复现"现场小窗口读数"：客户端上传链 + 小补丁 叠加后分数怎么走。

疑点：1 号 现场实测真人 −2.9 ~ −4.2（patch_px 160~165），可我这边把同一批人的补丁缩到
160px 只有 −7.6（max −5.15）。差 3~4 分不是尺寸一项能解释的，所以他那条链上还有别的损耗。

本脚本把三种损耗分离开：
    A  原生补丁（=我表里的口径）
    B  A 经过"客户端链"：整帧缩到 max_width=960 → 人脸上传 JPEG q80 → 服务端 q90
    C  B 再把补丁缩到 160px（小窗口）

如果 C ≈ −3，说明是"小窗口 × 二次编码"叠加，不是人变了；
如果 C 还在 −7，说明他那边还有别的东西（比如送上来的是整块 ROI 而不是人脸+22%）。

输出：鉴真基线测试\结果\验收\probe-live-chain.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server" / "core" / "face"))

import score_generated as sg                      # noqa: E402
import generated_head as gh                       # noqa: E402

OUT = sg.OUT_DIR / "probe-live-chain.json"
CLIENT_MAX_WIDTH = 960
CLIENT_Q = 80
SMALL_PX = 160


def biggest(det, img):
    boxes = det.detect(img)
    return max(boxes, key=lambda b: b[2] * b[3]) if boxes else None


def jpeg(img, q):
    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), int(q)])
    return cv2.imdecode(buf, cv2.IMREAD_COLOR) if ok else img


def to_short(patch, short):
    h, w = patch.shape[:2]
    cur = min(h, w)
    if cur == short:
        return patch
    s = short / float(cur)
    return cv2.resize(patch, (max(8, int(round(w * s))), max(8, int(round(h * s)))),
                      interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_CUBIC)


def main() -> None:
    ok, why = gh.autoload("dry-run")
    if not ok:
        raise SystemExit(f"autoload 失败：{why}")
    print(f"autoload {why}", flush=True)

    rows = [r for r in sg.build_rows(0) if r["label"] == "real"]
    by_clip: dict[str, list] = {}
    for r in rows:
        by_clip.setdefault(r["clip"], []).append(r)
    picks = []
    for clip, group in by_clip.items():
        picks.extend(group[:: max(1, len(group) // 3)][:3])       # 每条片子 3 帧
    det = sg.FaceDet()

    arms = {"A_native": [], "B_client_chain": [], "C_chain_small160": []}
    px_log = {"A": [], "B": [], "C": []}
    caps: dict[str, cv2.VideoCapture] = {}
    for r in picks:
        clip = r["clip"]
        if clip not in caps:
            caps[clip] = cv2.VideoCapture(str(sg.L0_DIR / clip))
        cap = caps[clip]
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(r["frame_idx"]))
        okk, frame = cap.read()
        if not okk:
            continue

        # A：原生帧上取补丁
        box = biggest(det, frame)
        if box is None:
            continue
        patch_a = sg.face_patch(frame, box)
        if patch_a is None:
            continue

        # B：整帧先按客户端口径缩到 960 宽，再从缩过的帧取补丁，并过 q80（上传）
        h, w = frame.shape[:2]
        if w > CLIENT_MAX_WIDTH:
            s = CLIENT_MAX_WIDTH / float(w)
            frame_c = cv2.resize(frame, (CLIENT_MAX_WIDTH, int(round(h * s))),
                                 interpolation=cv2.INTER_AREA)
        else:
            frame_c = frame
        box_c = biggest(det, frame_c)
        if box_c is None:
            continue
        patch_b = jpeg(sg.face_patch(frame_c, box_c), CLIENT_Q)

        patch_c = to_short(patch_b, SMALL_PX)

        for name, p in (("A_native", patch_a), ("B_client_chain", patch_b),
                        ("C_chain_small160", patch_c)):
            if p is None:
                continue
            out = gh.analyze(p)
            if out["score"] is not None:
                arms[name].append(out["score"])
                px_log[name[0]].append(min(p.shape[:2]))
    for c in caps.values():
        c.release()

    print()
    res = {}
    for name, v in arms.items():
        a = np.array(v)
        if not len(a):
            continue
        res[name] = {"n": int(len(a)), "p50": round(float(np.median(a)), 3),
                     "p95": round(float(np.percentile(a, 95)), 3),
                     "max": round(float(a.max()), 3),
                     "patch_px_p50": round(float(np.median(px_log[name[0]])), 1)}
        print(f"{name:<18} n={len(a):3d} 中位 {res[name]['p50']:+7.2f} "
              f"p95 {res[name]['p95']:+7.2f} max {res[name]['max']:+7.2f} "
              f"patch_px {res[name]['patch_px_p50']:.0f}")

    OUT.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"→ {OUT}")


if __name__ == "__main__":
    main()
