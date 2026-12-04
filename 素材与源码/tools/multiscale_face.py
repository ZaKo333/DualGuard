"""多尺度人脸查找：把"AI 特写糊满画面、YuNet 抓不到轮廓"的那些补回来。

背景：300 张生成图里有 54 张 `FaceDet.detect()` 返回空，其中 39 张是 `p2_elderly`
（整张画面就是一张脸的特写，没有完整的脸部轮廓）。直接中心裁剪会踩到
"这条轴对非人脸补丁也给高分"的坑（背景块 100% 过阈值），所以正解是
**先真的找到脸**：把画面缩小再检，命中框按比例映射回原图，仍走"人脸+22%"口径。

对外可用（1 号 可直接抄）：
    from multiscale_face import find_face
    box, used_scale = find_face(img, det)      # 失败返回 (None, 0.0)

自测 + 全量复测：
    python probe_multiscale.py            # 300 张生成图 + 300 帧真人
产物：
    鉴真基线测试\\结果\\验收\\probe-multiscale.json
    鉴真基线测试\\结果\\验收\\多尺度-补回样例.png
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import score_generated as sg  # noqa: E402

sys.path.insert(0, str(sg.WS / "素材与源码/server/core/face"))
import generated_head as gh  # noqa: E402

SCALES = (1.0, 0.5, 0.35, 0.25, 0.2)
MIN_SIDE = 40          # 缩小后画面短边低于这个就不试了


def clarify(img: np.ndarray) -> np.ndarray:
    """提亮暗部 + 拉对比：专门救 p6_lowlight 那种整张欠曝的脸。"""
    lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)
    l, a, b = cv2.split(lab)
    l = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(8, 8)).apply(l)
    out = cv2.cvtColor(cv2.merge([l, a, b]), cv2.COLOR_LAB2BGR)
    return cv2.convertScaleAbs(out, alpha=1.15, beta=10)


def _scan(img: np.ndarray, det, scales):
    h, w = img.shape[:2]
    for s in scales:
        if min(h, w) * s < MIN_SIDE:
            continue
        work = img if s == 1.0 else cv2.resize(
            img, (max(1, int(w * s)), max(1, int(h * s))), interpolation=cv2.INTER_AREA)
        found = det.detect(work)
        if not found:
            continue
        x, y, bw, bh = max(found, key=lambda b: b[2] * b[3])[:4]
        return (x / s, y / s, bw / s, bh / s), s
    return None, 0.0


def find_face(img: np.ndarray, det, scales=SCALES, enhance: bool = True):
    """从原尺度一路缩小找脸。返回 (box, scale)；全失败返回 (None, 0.0)。

    box 已映射回原图坐标，格式 (x, y, w, h)，可直接喂 face_patch。
    enhance=True 时，若原图全尺度失败，再用 CLAHE 提亮版扫一遍（救欠曝的脸）。
    """
    box, s = _scan(img, det, scales)
    if box is not None:
        return box, s
    if enhance:
        box, s = _scan(clarify(img), det, scales)
        if box is not None:
            return box, -s if s else 0.0      # 负号表示"提亮后才找到"，便于统计
    return None, 0.0


def montage(items, out: Path, cols: int = 6, cell: int = 200) -> None:
    if not items:
        return
    rows = (len(items) + cols - 1) // cols
    sheet = np.full((rows * cell, cols * cell, 3), 20, np.uint8)
    for i, (img, label) in enumerate(items):
        r, c = divmod(i, cols)
        th = cv2.resize(img, (cell, cell), interpolation=cv2.INTER_AREA)
        sheet[r * cell:(r + 1) * cell, c * cell:(c + 1) * cell] = th
        cv2.putText(sheet, label, (c * cell + 6, r * cell + cell - 8),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.42, (255, 255, 255), 1, cv2.LINE_AA)
    cv2.imencode(".png", sheet)[1].tofile(str(out))


def main() -> int:
    ok, why = gh.autoload("enforce")
    print("[head]", ok, why, flush=True)
    det = sg.FaceDet()

    gens = sg.build_rows(0)
    res = {"gen": {"n": 0, "hit_orig": 0, "hit_multi": 0, "miss": 0, "by_scale": {}},
           "real": {"n": 0, "hit_orig": 0, "hit_multi": 0, "miss": 0, "by_scale": {}}}

    samples = []
    for arm, want in (("gen", "gen"), ("real", "real")):
        for r in gens:
            if r["label"] != want:
                continue
            img = sg.imread(r["path"])
            if img is None:
                continue
            res[arm]["n"] += 1
            box, s = find_face(img, det)
            if box is None:
                res[arm]["miss"] += 1
                continue
            if s == 1.0:
                res[arm]["hit_orig"] += 1
                continue
            res[arm]["hit_multi"] += 1
            key = f"{s:g}"
            res[arm]["by_scale"][key] = res[arm]["by_scale"].get(key, 0) + 1
            patch = sg.face_patch(img, box)
            if patch is None:
                continue
            o = gh.analyze(sg.jpeg_roundtrip(patch))
            r["_ms_scale"], r["_ms_score"] = s, o["score"]
            r["_ms_px"] = int(min(patch.shape[:2]))
            if arm == "gen" and len(samples) < 12:
                thumb = cv2.resize(img, (200, 200), interpolation=cv2.INTER_AREA)
                samples.append((thumb, f"x{s:g} {o['score']:+.1f} {r['_ms_px']}px"))

    ms = [r["_ms_score"] for r in gens
          if r["label"] == "gen" and r.get("_ms_score") is not None]
    res["gen"]["recovered_scores"] = {
        "n": len(ms),
        "median": round(float(np.median(ms)), 2) if ms else None,
        "min": round(float(min(ms)), 2) if ms else None,
        "max": round(float(max(ms)), 2) if ms else None,
        "over_thr": int(sum(1 for v in ms if v >= 0)),
    }
    total = res["gen"]["hit_orig"] + res["gen"]["hit_multi"]
    res["gen"]["coverage"] = round(total / max(1, res["gen"]["n"]), 4)

    (sg.OUT_DIR / "probe-multiscale.json").write_text(
        json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    montage(samples, sg.OUT_DIR / "多尺度-补回样例.png")

    g = res["gen"]
    print(f"[gen] n={g['n']} 原尺度 {g['hit_orig']} 多尺度补回 {g['hit_multi']} "
          f"仍失败 {g['miss']} → 覆盖 {g['coverage']*100:.1f}%  {g['by_scale']}", flush=True)
    print(f"[gen] 补回分数 {g['recovered_scores']}", flush=True)
    rl = res["real"]
    print(f"[real] n={rl['n']} 原尺度 {rl['hit_orig']} 多尺度补回 {rl['hit_multi']} "
          f"仍失败 {rl['miss']}  {rl['by_scale']}", flush=True)
    print("[done]", sg.OUT_DIR / "probe-multiscale.json", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
