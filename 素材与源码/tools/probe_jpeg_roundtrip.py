"""补丁已经被压过一次 JPEG（部署链 q80 / 复核链 q92），而 `preprocess()` 里还有一次
q90 往返。这里量化"要不要做这次往返"：

- A 臂：现状（`preprocess()` 内部 q90 往返）
- B 臂：跳过往返（补丁直接缩到 224）

两侧样本同口径：`face_patch`（人脸 + 0.22*max(w,h)）→ q80 编码（模拟客户端上行）
→ 分别走 A/B 两臂。输出 ``鉴真基线测试/结果/验收/probe-jpeg-roundtrip.json``。
"""
from __future__ import annotations

import argparse
import json
import statistics as st
import sys
from pathlib import Path

import cv2
import numpy as np

WS = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(WS / "素材与源码"))
sys.path.insert(0, str(WS / "素材与源码" / "tools"))

import score_generated as sg            # noqa: E402
from server.core.face import generated_scorer as gs   # noqa: E402
from server.core.face import generated_head as gh      # noqa: E402

OUT = WS / "鉴真基线测试" / "结果" / "验收"
L0 = WS / "鉴真基线测试" / "视频" / "v2" / "L0"


def q80(bgr: np.ndarray) -> np.ndarray:
    ok, buf = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
    return cv2.imdecode(buf, cv2.IMREAD_COLOR) if ok else bgr


def real_patches(n: int, det) -> list[np.ndarray]:
    """从 L0 每条视频均匀取 n/7 帧，裁 face_patch 后过 q80。"""
    out: list[np.ndarray] = []
    clips = sorted(L0.glob("*.mp4"))
    per = max(1, n // max(1, len(clips)))
    for clip in clips:
        cap = cv2.VideoCapture(str(clip))
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if total <= 0:
            cap.release()
            continue
        idxs = [int(total * (k + 0.5) / per) for k in range(per)]
        for idx in idxs:
            cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            boxes = det.detect(frame)
            if not boxes:
                continue
            box = max(boxes, key=lambda b: b[2] * b[3])
            patch = sg.face_patch(frame, box)
            if patch is None or min(patch.shape[:2]) < 200:
                continue
            out.append(q80(patch))
        cap.release()
    return out


def gen_patches(n: int, det) -> list[np.ndarray]:
    out: list[np.ndarray] = []
    files = sorted((WS / "_对话与产物" / "模型" / "gen300").glob("g*.png"))[: n * 3]
    for f in files:
        if len(out) >= n:
            break
        img = sg.read_img(f) if hasattr(sg, "read_img") else cv2.imdecode(
            np.fromfile(str(f), dtype=np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            continue
        boxes = det.detect(img)
        if not boxes:
            continue
        box = max(boxes, key=lambda b: b[2] * b[3])
        patch = sg.face_patch(img, box)
        if patch is None or min(patch.shape[:2]) < 200:
            continue
        out.append(q80(patch))
    return out


def stat(vals: list[float]) -> dict:
    if not vals:
        return {}
    s = sorted(vals)
    return {
        "n": len(s),
        "min": round(s[0], 4),
        "p05": round(s[max(0, int(0.05 * len(s)) - 1)], 4),
        "p50": round(st.median(s), 4),
        "p95": round(s[min(len(s) - 1, int(0.95 * len(s)))], 4),
        "max": round(s[-1], 4),
        "over_thr0": sum(1 for v in s if v >= 0.0),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--real", type=int, default=42)
    ap.add_argument("--gen", type=int, default=42)
    args = ap.parse_args()

    from client.facedet import FaceDet
    det = FaceDet()

    ok, why = gh.autoload("enforce")
    print(f"[head] {ok} {why}")
    sc = gh._scorer                        # 已注入的 Scorer
    rp = real_patches(args.real, det)
    gp = gen_patches(args.gen, det)
    print(f"[样本] 真人 {len(rp)} 张 / 生成 {len(gp)} 张（都已过 q80）")

    keep = gs._jpeg
    res: dict[str, dict[str, dict]] = {}

    for arm, fn in (("A_现状q90往返", keep), ("B_跳过往返", lambda b, q=90: b)):
        gs._jpeg = fn
        # 重新污染 preprocess 使用的函数引用
        gs.preprocess.__globals__["_jpeg"] = fn
        rs = [sc.score(p) for p in rp]
        gsv = [sc.score(p) for p in gp]
        res[arm] = {"real": stat(rs), "gen": stat(gsv),
                    "margin_at_thr4_6": round(min(gsv) - max(rs), 3) if rs and gsv else None}
        print(f"  {arm}: 真人 p50 {res[arm]['real']['p50']:+.2f} max {res[arm]['real']['max']:+.2f} | "
              f"生成 p50 {res[arm]['gen']['p50']:+.2f} min {res[arm]['gen']['min']:+.2f} | "
              f"间隔 {res[arm]['margin_at_thr4_6']}")

    gs._jpeg = keep
    gs.preprocess.__globals__["_jpeg"] = keep

    out = {"real_n": len(rp), "gen_n": len(gp), "arms": res,
           "note": "A=preprocess 内部 q90 往返（训练链口径）；B=跳过；样本先过 q80 模拟上行"}
    (OUT / "probe-jpeg-roundtrip.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[done] → {OUT / 'probe-jpeg-roundtrip.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
