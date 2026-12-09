"""量"会议窗口多大 / 人像占多高"才够判定轴用 —— 给演示检查单一条硬指标。

## 为什么需要这个

2026-12-09 15:42 的真机会话（`GET /api/sessions`）里：

    patch_px_median=89   degraded_ratio=0.846   first_alarm_ms=15049

判定轴对 89px 的补丁**直接不判**（`generated_head.MIN_PATCH_PX=160`、会话闸门
`patch_px<200 → not_supported`），所以现场那张「综合判定」卡只能是"证据不足"。
问题不是模型，是**人头在画面里太小**。

这次要回答的是可执行的问题：会议室窗口开多大、人离镜头多近，才能稳定拿到
≥200px（能判）甚至 ≥300px（满档）的补丁。

## 做法

按真实链路复刻三层，只扫两个变量：

    canvas: 会议窗口画面 W×round(W*9/16)，方向 = 对端视频铺满窗口
    hf    : 人头短边占画面**高度**的比例（0.15 = 人坐得远，0.50 = 半身特写）
    链路  : 缩到 min(W,960) 宽（客户端 max_width=960）→ JPEG q80 → 检脸 → 取补丁 → 判定头

对每个 (W, hf) 组合，投 8 张生成脸 + 6 帧真人脸，记录：

    face_short_in_capture  链路后画面里人头的短边像素
    patch_px               补丁边长（人脸框 + 0.22×max(w,h)）
    score / state          判定头输出

输出 `结果\\验收\\window-size.json` 与 `-samples.csv`。

## 读法

`patch_px ≈ 1.58 × face_short`（719 帧实测 p50 1.584、p10 1.554、p90 1.610）。
所以"补丁 ≥200"等价于"上传画面里人头短边 ≥127px"，"补丁 ≥300"等价于"≥190px"。
本脚本用真实链路再验一遍这个换算，并给出"窗口宽度 × 人像占比"的查表。

用法：
    python tools\\probe_window_size.py
    python tools\\probe_window_size.py --gen 8 --real 6
"""

from __future__ import annotations

import argparse
import csv
import json
import statistics as st
import sys
from pathlib import Path

import cv2
import numpy as np

SRC = Path(__file__).resolve().parents[1]
WS = SRC.parent
sys.path.insert(0, str(SRC))
sys.path.insert(0, str(SRC / "tools"))

import score_generated as sg  # noqa: E402

from client.facedet import FaceDet  # noqa: E402
from server.core.face import generated_head as gh  # noqa: E402

GEN_DIR = WS / "_对话与产物" / "模型" / "gen300"
L0_DIR = WS / "鉴真基线测试" / "视频" / "v2" / "L0"
OUT_DIR = WS / "鉴真基线测试" / "结果" / "验收"

WIDTHS = (640, 800, 960, 1280, 1920)
FRACS = (0.15, 0.20, 0.25, 0.35, 0.50)
CAPTURE_MAX_W = 960      # client/capture.py 的 max_width
PATCH_PER_FACE = 1.58    # 719 帧实测


def read_img(p: Path):
    return cv2.imdecode(np.fromfile(str(p), dtype=np.uint8), cv2.IMREAD_COLOR)


def pick(det: FaceDet, img):
    """`FaceDet.detect()` 返回**框的列表**（不是单个框），取面积最大的那个。"""
    boxes = det.detect(img)
    if not boxes:
        return None
    return max(boxes, key=lambda b: b[2] * b[3])


def compose(face_bgr: np.ndarray, box, canvas_w: int, frac: float):
    """把脸铺到 canvas 上，使人头短边 = frac × 画面高。返回 (canvas, 期望人头短边)。"""
    canvas_h = int(round(canvas_w * 9 / 16))
    x, y, w, h = box[:4]
    target = frac * canvas_h

    # 背景：暗色渐变 + 轻噪声。**不要用同一张脸的模糊图**——检脸器会把它当成一张大脸，
    # 于是量到的补丁是背景而不是前景（第一版就踩了这个坑，patch_px 与 frac 不单调）。
    gx = np.linspace(28, 52, canvas_w, dtype=np.float32)[None, :]
    gy = np.linspace(22, 44, canvas_h, dtype=np.float32)[:, None]
    bg = np.clip(gx + gy, 0, 255)
    bg = np.repeat(bg[:, :, None], 3, axis=2)
    rng = np.random.default_rng(12345)
    bg = np.clip(bg + rng.normal(0, 2.0, bg.shape), 0, 255).astype(np.uint8)

    # 前景：裁到脸框附近（多留 0.6 边距当肩膀/脖子），再缩到目标尺寸
    pad = int(max(w, h) * 0.6)
    x0, y0 = max(0, x - pad), max(0, y - pad)
    x1, y1 = min(face_bgr.shape[1], x + w + pad), min(face_bgr.shape[0], y + h + pad)
    fg = face_bgr[y0:y1, x0:x1]
    k = target / max(1, min(w, h))
    fg = cv2.resize(fg, (max(8, int(fg.shape[1] * k)), max(8, int(fg.shape[0] * k))),
                    interpolation=cv2.INTER_CUBIC)

    # 居中贴（超出画布就裁）
    cx, cy = canvas_w // 2, canvas_h // 2
    hx, hy = fg.shape[1] // 2, fg.shape[0] // 2
    sx0, sy0 = cx - hx, cy - hy
    dx0, dy0 = max(0, sx0), max(0, sy0)
    dx1, dy1 = min(canvas_w, sx0 + fg.shape[1]), min(canvas_h, sy0 + fg.shape[0])
    canvas = bg.copy()
    canvas[dy0:dy1, dx0:dx1] = fg[dy0 - sy0:dy1 - sy0, dx0 - sx0:dx1 - sx0]
    return canvas, target


def client_chain(frame: np.ndarray) -> np.ndarray:
    """客户端上行：长边超 960 就缩，然后 JPEG q80。"""
    h, w = frame.shape[:2]
    if w > CAPTURE_MAX_W:
        k = CAPTURE_MAX_W / w
        frame = cv2.resize(frame, (CAPTURE_MAX_W, max(1, int(h * k))), interpolation=cv2.INTER_AREA)
    return sg.jpeg_roundtrip(frame)


def collect_gen(det: FaceDet, n: int):
    out = []
    for p in sorted(GEN_DIR.glob("*.png")):
        img = read_img(p)
        if img is None:
            continue
        box = pick(det, img)
        if box is None:
            continue
        out.append((p.name, img, box))
        if len(out) >= n:
            break
    return out


def collect_real(det: FaceDet, n: int):
    out = []
    clips = sorted(L0_DIR.glob("*.mp4"))
    for clip in clips:
        cap = cv2.VideoCapture(str(clip))
        if not cap.isOpened():
            continue
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        step = max(1, total // 40)
        got = 0
        for i in range(0, total, step):
            cap.set(cv2.CAP_PROP_POS_FRAMES, i)
            ok, frame = cap.read()
            if not ok:
                continue
            box = pick(det, frame)
            if box is None:
                continue
            out.append((f"{clip.stem}#{i}", frame, box))
            got += 1
            if got >= 2:
                break
        cap.release()
        if len(out) >= n:
            break
    return out[:n]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gen", type=int, default=8)
    ap.add_argument("--real", type=int, default=6)
    args = ap.parse_args()

    if not gh.autoload("enforce")[0]:
        print("[ERROR] 判定头没起来")
        return 2
    det = FaceDet()

    gens = collect_gen(det, args.gen)
    reals = collect_real(det, args.real)
    print(f"生成 {len(gens)} 张 / 真人 {len(reals)} 帧；窗口宽度 {WIDTHS}；人像占比 {FRACS}")
    print(f"判定头 thr={gh.THR}  min_patch_px={gh.MIN_PATCH_PX}")

    rows = []
    for tag, items in (("gen", gens), ("real", reals)):
        for name, img, box in items:
            for cw in WIDTHS:
                for frac in FRACS:
                    canvas, want = compose(img, box, cw, frac)
                    chained = client_chain(canvas)
                    b2 = pick(det, chained)
                    if b2 is None:
                        rows.append(dict(kind=tag, src=name, canvas_w=cw, frac=frac,
                                         want_face=round(want, 1), face_short=0,
                                         patch_px=0, score=None, state="no_face"))
                        continue
                    patch = sg.face_patch(chained, b2)
                    res = gh.analyze(patch)
                    sc = res.get("score")   # 尺寸不够时是 None（not_supported），别 float(None)
                    rows.append(dict(kind=tag, src=name, canvas_w=cw, frac=frac,
                                     want_face=round(want, 1),
                                     face_short=round(float(min(b2[2], b2[3])), 1),
                                     patch_px=int(min(patch.shape[:2])),   # 闸门看的是短边，补丁不是正方的,
                                     score=(round(float(sc), 4) if sc is not None else None),
                                     state=res["state"]))
            print(f"  {tag} {name} 完成")

    # 汇总：按 (kind, canvas_w, frac) 聚合
    summary = []
    for cw in WIDTHS:
        for frac in FRACS:
            for kind in ("gen", "real"):
                sub = [r for r in rows if r["kind"] == kind and r["canvas_w"] == cw and r["frac"] == frac]
                ok = [r for r in sub if r["state"] != "no_face"]
                if not ok:
                    summary.append(dict(canvas_w=cw, frac=frac, kind=kind, n=len(sub),
                                        no_face=len(sub) - len(ok)))
                    continue
                scored = [r for r in ok if r["score"] is not None]
                summ = dict(
                    canvas_w=cw, frac=frac, kind=kind, n=len(sub), no_face=len(sub) - len(ok),
                    face_short_p50=round(st.median([r["face_short"] for r in ok]), 1),
                    patch_px_p50=int(st.median([r["patch_px"] for r in ok])),
                    patch_px_min=min(r["patch_px"] for r in ok),
                    score_p50=(round(st.median([r["score"] for r in scored]), 3) if scored else None),
                )
                if kind == "gen":
                    summ["hit"] = sum(1 for r in ok if r["state"] == "suspected")
                    summ["judged"] = sum(1 for r in ok if r["state"] != "not_supported")
                else:
                    summ["fp"] = sum(1 for r in ok if r["state"] == "suspected")
                    summ["judged"] = sum(1 for r in ok if r["state"] != "not_supported")
                summary.append(summ)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "window-size.json").write_text(
        json.dumps(dict(rows=rows, summary=summary,
                        patch_per_face=PATCH_PER_FACE,
                        capture_max_w=CAPTURE_MAX_W,
                        widths=list(WIDTHS), fracs=list(FRACS),
                        thr=gh.THR, min_patch_px=gh.MIN_PATCH_PX),
                   ensure_ascii=False, indent=1), encoding="utf-8")
    with open(OUT_DIR / "window-size-samples.csv", "w", newline="", encoding="utf-8-sig") as fh:
        wr = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        wr.writeheader()
        wr.writerows(rows)

    # 控制台：只打"补丁尺寸 + 生成命中/真人误报"两列，便于直接读
    print("\n窗口宽度 × 人像占高 → 补丁 p50 / 生成命中 / 真人误报")
    hdr = "        " + "".join(f"{f:>18.2f}" for f in FRACS)
    print(hdr)
    for cw in WIDTHS:
        line = f"{cw:>6}  "
        for frac in FRACS:
            g = next(s for s in summary if s["canvas_w"] == cw and s["frac"] == frac and s["kind"] == "gen")
            r = next(s for s in summary if s["canvas_w"] == cw and s["frac"] == frac and s["kind"] == "real")
            if g.get("patch_px_p50"):
                line += f"  {g['patch_px_p50']:>4}px {g.get('hit', 0):>2}/{g.get('judged', 0):<2} {r.get('fp', 0):>2}fp"
            else:
                line += "       无脸      "
        print(line)
    print("\n明细 %s\n汇总 %s" % (OUT_DIR / "window-size-samples.csv", OUT_DIR / "window-size.json"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
