"""补丁尺寸对分数的影响：同一张脸，缩到不同 patch_px 再打分。

起因：1 号 的真机帧表（patch_px 中位 399）真人 max −5.01，但他在小窗口现场实测
patch_px 160~165 时读到 −2.9~−4.2。差 5 分不是人变了，是补丁变小了。

要回答的问题：
    1. 分数随补丁尺寸怎么走（单调？还是某档突变）；
    2. 生成侧是不是同向走（同向 → 间隔稳定，一条阈值能扛；反向 → 必须分档）；
    3. 小补丁要不要直接拒（如果间隔塌了，就别在小补丁上给分）。

输出：鉴真基线测试\结果\验收\probe-patch-size.json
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

OUT = sg.OUT_DIR / "probe-patch-size.json"
SIZES = [160, 200, 250, 300, 350]
N_PER_ARM = 24


def to_short(patch: np.ndarray, short: int) -> np.ndarray:
    """把补丁等比缩到短边=short（不裁、不补）。"""
    h, w = patch.shape[:2]
    cur = min(h, w)
    if cur == short:
        return patch
    s = short / float(cur)
    return cv2.resize(patch, (max(8, int(round(w * s))), max(8, int(round(h * s)))),
                      interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_CUBIC)


def biggest(det, img: np.ndarray):
    """最大人脸框（FaceDet.detect 返回 (x,y,w,h,score) 列表）。"""
    boxes = det.detect(img)
    if not boxes:
        return None
    return max(boxes, key=lambda b: b[2] * b[3])


def real_patches(n: int) -> list[dict]:
    """真人：回 L0 原视频取帧，按线上口径（脸+22%）出补丁。"""
    rows = sg.build_rows(0)
    real = [r for r in rows if r["label"] == "real"]
    # 跨 7 条片子均匀取，别全挤在第一条
    by_clip: dict[str, list] = {}
    for r in real:
        by_clip.setdefault(r["clip"], []).append(r)
    picks = []
    per = max(1, n // max(1, len(by_clip)))
    for clip, group in by_clip.items():
        picks.extend(group[::max(1, len(group) // per)][:per])
    picks = picks[:n]

    det = sg.FaceDet()
    caps: dict[str, cv2.VideoCapture] = {}
    out = []
    for r in picks:
        clip = r["clip"]
        if clip not in caps:
            caps[clip] = cv2.VideoCapture(str(sg.L0_DIR / clip))
        cap = caps[clip]
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(r["frame_idx"]))
        ok, frame = cap.read()
        if not ok:
            continue
        box = biggest(det, frame)
        if box is None:
            continue
        patch = sg.face_patch(frame, box)
        if patch is None:
            continue
        out.append({"file": r["file"], "person": r["file"][:3], "patch": patch})
    for c in caps.values():
        c.release()
    return out


def gen_patches(n: int) -> list[dict]:
    rows = sg.build_rows(0)
    gen = [r for r in rows if r["label"] == "gen"][:n]
    det = sg.FaceDet()
    out = []
    for r in gen:
        img = sg.imread(r["path"])
        if img is None:
            continue
        box = biggest(det, img)
        box = box if box is not None else (img.shape[1] / 4, img.shape[0] / 4,
                                           img.shape[1] / 2, img.shape[0] / 2, 1.0)
        patch = sg.face_patch(img, box)
        if patch is None:
            continue
        out.append({"file": r["file"], "person": "gen", "patch": patch})
    return out


def sweep(items: list[dict]) -> dict:
    """每个尺寸档一组中位数。"""
    res: dict[str, list[float]] = {"native": []}
    for s in SIZES:
        res[str(s)] = []
    native_px = []
    for it in items:
        p = it["patch"]
        native_px.append(min(p.shape[:2]))
        out = gh.analyze(p)
        if out["score"] is not None:
            res["native"].append(out["score"])
        for s in SIZES:
            q = to_short(p, s)
            o = gh.analyze(q)
            if o["score"] is not None:
                res[str(s)].append(o["score"])
    return {
        "n": len(items),
        "native_patch_px": {"p05": round(float(np.percentile(native_px, 5)), 1),
                            "p50": round(float(np.median(native_px)), 1),
                            "p95": round(float(np.percentile(native_px, 95)), 1)},
        "by_size": {k: {"n": len(v),
                        "p50": round(float(np.median(v)), 3),
                        "p95": round(float(np.percentile(v, 95)), 3),
                        "max": round(float(np.max(v)), 3)} for k, v in res.items() if v},
    }


def main() -> None:
    ok, why = gh.autoload("dry-run")
    if not ok:
        raise SystemExit(f"autoload 失败：{why}")
    print(f"autoload {why}", flush=True)

    print("取真人补丁…", flush=True)
    reals = real_patches(N_PER_ARM)
    print(f"  真人 {len(reals)} 张", flush=True)
    print("取生成补丁…", flush=True)
    gens = gen_patches(N_PER_ARM)
    print(f"  生成 {len(gens)} 张", flush=True)

    print("真人扫描…", flush=True)
    r = sweep(reals)
    print("生成扫描…", flush=True)
    g = sweep(gens)

    print("\n-- 真人 --")
    for k, v in r["by_size"].items():
        print(f"  {k:>7s}: n={v['n']:2d} 中位 {v['p50']:+7.2f} p95 {v['p95']:+7.2f} max {v['max']:+7.2f}")
    print("-- 生成 --")
    for k, v in g["by_size"].items():
        print(f"  {k:>7s}: n={v['n']:2d} 中位 {v['p50']:+7.2f} p05 {v['p95']:+7.2f} min {v['max']:+7.2f}")
    gaps = {}
    for k in r["by_size"]:
        if k in g["by_size"]:
            gaps[k] = round(g["by_size"][k]["p50"] - r["by_size"][k]["p50"], 2)
    print("-- 间隔（生成中位 − 真人中位）--")
    for k, v in gaps.items():
        print(f"  {k:>7s}: {v:+.2f}")
    print(f"\n真人 native 补丁短边分布 {r['native_patch_px']}")

    OUT.write_text(json.dumps({"real": r, "gen": g, "gap": gaps}, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    print(f"→ {OUT}")


if __name__ == "__main__":
    main()
