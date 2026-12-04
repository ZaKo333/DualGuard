"""挑比赛演示素材：从 300 张生成脸 + 300 帧真人里选"看着像真人、判定又稳"的几张。

挑选标准（都可量化，别凭感觉）：

1. **能检出脸**（检不到脸的当场没有徽标，等于演示失败）
2. **判定裕度够**：分数 ≥ +2.0（阈值 0.0，留 2 分余量）
3. **脸占画面适中**：人脸框面积占比 0.15~0.50（避开"糊满画面"的特写，那是已知缺口）
4. **补丁 ≥220px**（线上 `low_conf_px` 是 200，低于就变"观察中"）
5. **像真人**：亮度/饱和度/彩度/锐度四项与真人 300 帧的中位距离最小
   （生成图常见的"过艳、过锐、过亮"会被这一项扣掉）

输出：
    鉴真基线测试\\结果\\验收\\演示素材清单.csv       候选全表（含未入选）
    鉴真基线测试\\结果\\验收\\演示素材-入选.png      入选图拼版，肉眼复核用
"""
from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import score_generated as sg  # noqa: E402

sys.path.insert(0, str(sg.WS / "素材与源码/server/core/face"))
import generated_head as gh  # noqa: E402

OUT = sg.OUT_DIR
TOP_PER_GROUP = 2
N_REAL_SHOW = 6


def colourfulness(bgr: np.ndarray) -> float:
    """Hasler-Süsstrunk 彩度指标：越艳越大。"""
    b, g, r = cv2.split(bgr.astype(np.float32))
    rg, yb = r - g, 0.5 * (r + g) - b
    return float(np.hypot(rg.std(), yb.std()) + 0.3 * np.hypot(rg.mean(), yb.mean()))


def look_feats(patch_bgr: np.ndarray) -> dict:
    p224 = sg.to_224(patch_bgr)
    hsv = cv2.cvtColor(p224, cv2.COLOR_BGR2HSV)
    gray = cv2.cvtColor(p224, cv2.COLOR_BGR2GRAY)
    return {
        "brightness": float(gray.mean()),
        "sat": float(hsv[:, :, 1].mean()),
        "colour": colourfulness(p224),
        "lap_var": sg.lap_var(cv2.cvtColor(p224, cv2.COLOR_BGR2RGB)),
    }


def robust_z(value: float, ref: np.ndarray) -> float:
    med = float(np.median(ref))
    mad = float(np.median(np.abs(ref - med))) or 1.0
    return abs(value - med) / (1.4826 * mad)


def sig(patch_bgr: np.ndarray) -> np.ndarray:
    """24×24 灰度指纹（去均值归一），用来剔除"同一张脸换个角度又选一次"。"""
    g = cv2.cvtColor(cv2.resize(patch_bgr, (24, 24), interpolation=cv2.INTER_AREA),
                     cv2.COLOR_BGR2GRAY).astype(np.float32).ravel()
    g -= g.mean()
    n = np.linalg.norm(g)
    return g / n if n else g


def main() -> int:
    ok, why = gh.autoload("enforce")
    print("[head]", ok, why, flush=True)
    det = sg.FaceDet()

    gen_meta = sg.read_manifest(sg.GEN / "gen_manifest.csv")
    real_meta = sg.read_manifest(sg.REAL / "real_manifest.csv")

    # 先过真人：既是候选，也是"像真人"的参照分布
    reals = []
    for name in sorted(real_meta):
        p = sg.REAL / "512" / name
        img = sg.imread(p)
        if img is None:
            continue
        box = det.detect(img)
        if not box:
            continue
        b = max(box, key=lambda t: t[2] * t[3])
        patch = sg.face_patch(img, b)
        if patch is None:
            continue
        o = gh.analyze(sg.jpeg_roundtrip(patch))
        reals.append({"file": name, "kind": "real", "group": real_meta[name].get("clip", ""),
                      "score": o["score"], "state": o["state"],
                      "patch_px": int(min(patch.shape[:2])),
                      "cover": round(float(b[2] * b[3]) / (img.shape[0] * img.shape[1]), 3),
                      "aspect": round(float(b[2]) / max(1.0, float(b[3])), 3),
                      **look_feats(patch)})
        if len(reals) % 100 == 0:
            print(f"  real {len(reals)}", flush=True)

    ref = {k: np.array([r[k] for r in reals], dtype=float)
           for k in ("brightness", "sat", "colour", "lap_var")}
    print(f"[real] {len(reals)} 帧可用，参照中位："
          f"亮度 {np.median(ref['brightness']):.1f} 饱和 {np.median(ref['sat']):.1f} "
          f"彩度 {np.median(ref['colour']):.1f} 锐度 {np.median(ref['lap_var']):.1f}", flush=True)

    gens = []
    files = sorted(sg.GEN.glob("g*.png"))
    files = [p for p in files if p.name in gen_meta]
    for i, p in enumerate(files, 1):
        img = sg.imread(p)
        if img is None:
            continue
        box = det.detect(img)
        m = gen_meta[p.name]
        rec = {"file": p.name, "kind": "gen", "group": m.get("prompt_id", ""),
               "score": None, "state": "no_face", "patch_px": 0, "cover": 0.0}
        if box:
            b = max(box, key=lambda t: t[2] * t[3])
            patch = sg.face_patch(img, b)
            if patch is not None:
                o = gh.analyze(sg.jpeg_roundtrip(patch))
                rec.update({"score": o["score"], "state": o["state"],
                            "patch_px": int(min(patch.shape[:2])),
                            "cover": round(float(b[2] * b[3]) / (img.shape[0] * img.shape[1]), 3),
                            "aspect": round(float(b[2]) / max(1.0, float(b[3])), 3),
                            "_sig": sig(patch),
                            **look_feats(patch)})
        if rec.get("lap_var") is not None:
            rec["look_z"] = round(sum(robust_z(rec[k], ref[k])
                                      for k in ("brightness", "sat", "colour", "lap_var")), 3)
        gens.append(rec)
        if i % 50 == 0:
            print(f"  gen {i}/{len(files)}", flush=True)

    # 入选条件：能检脸 + 裕度 + 占屏适中 + 正脸（框接近方形）+ 不像特写/剪影
    def good(g):
        return (g["score"] is not None and g["score"] >= 2.0
                and g["patch_px"] >= 220
                and 0.15 <= g["cover"] <= 0.50
                and 0.72 <= g.get("aspect", 1.0) <= 1.20        # 侧脸/半张脸的框会很窄（<0.72 基本是侧脸）
                and 90 <= g.get("brightness", 0) <= 195          # 太暗的截图看着像坏了
                and g.get("look_z", 99) <= 11.0)                 # 与真人分布的距离

    pool = [g for g in gens if good(g)]
    print(f"[筛选] 可用 {len(pool)}/{len(gens)}（检出+裕度+占比+补丁尺寸）", flush=True)

    # 每组按"像真人"排序，取前 TOP_PER_GROUP；同一张脸不重复入选
    picks = []
    picked_sigs: list[np.ndarray] = []
    for grp in sorted({g["group"] for g in pool}):
        cand = sorted([g for g in pool if g["group"] == grp],
                      key=lambda g: (g["look_z"], -g["score"]))
        got = 0
        for c in cand:
            s = c.get("_sig")
            if s is not None and any(float(s @ p) > 0.90 for p in picked_sigs):
                continue                                    # 与已选的脸太像，跳过
            picks.append(c)
            if s is not None:
                picked_sigs.append(s)
            got += 1
            if got >= TOP_PER_GROUP:
                break
        print(f"  {grp}: 候选 {len(cand)} 取 {got} 张"
              f"（最好 look_z {cand[0]['look_z']:.2f} score {cand[0]['score']:+.2f} "
              f"cover {cand[0]['cover']:.2f}）", flush=True)

    # 参照真人：每条视频取一帧（避免拼版里全是同一个人），取该条最接近其中位分数的
    by_clip: dict[str, list[dict]] = {}
    for r in reals:
        by_clip.setdefault(r["group"], []).append(r)
    real_show = []
    for clip in sorted(by_clip):
        g = by_clip[clip]
        m = float(np.median([x["score"] for x in g]))
        real_show.append(min(g, key=lambda x: abs(x["score"] - m)))
    real_show = real_show[:N_REAL_SHOW]

    rows = picks + real_show
    for r in rows:
        r["picked"] = "yes"
    for r in gens + reals:
        r.setdefault("picked", "")

    cols = ["file", "kind", "group", "state", "score", "patch_px", "cover", "aspect", "look_z",
            "brightness", "sat", "colour", "lap_var", "picked"]
    with open(OUT / "演示素材清单.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for r in rows + [x for x in gens + reals if not x.get("picked")]:
            w.writerow({k: (round(v, 3) if isinstance(v, float) else v) for k, v in r.items()
                        if k in cols})

    # 拼版：入选的生成图 + 参照真人
    thumbs = []
    for r in picks:
        img = sg.imread(sg.GEN / r["file"])
        if img is not None:
            thumbs.append((img, f"{r['file'][:14]} {r['score']:+.1f} {r['patch_px']}px"))
    for r in rows[len(picks):]:
        img = sg.imread(sg.REAL / "512" / r["file"])
        if img is not None:
            thumbs.append((img, f"REAL {r['score']:+.1f} {r['patch_px']}px"))

    if thumbs:
        cell = 240
        cols_n = 6
        rows_n = (len(thumbs) + cols_n - 1) // cols_n
        sheet = np.full((rows_n * (cell + 22), cols_n * cell, 3), 24, np.uint8)
        for i, (img, label) in enumerate(thumbs):
            r0, c0 = divmod(i, cols_n)
            y0, x0 = r0 * (cell + 22), c0 * cell
            sheet[y0:y0 + cell, x0:x0 + cell] = cv2.resize(img, (cell, cell),
                                                           interpolation=cv2.INTER_AREA)
            cv2.putText(sheet, label, (x0 + 4, y0 + cell + 15), cv2.FONT_HERSHEY_SIMPLEX,
                        0.38, (200, 200, 200), 1, cv2.LINE_AA)
        sheet_path = OUT / "演示素材-入选.png"
        ok2, buf = cv2.imencode(".png", sheet)
        if ok2:
            buf.tofile(str(sheet_path))

    summary = {
        "gen_total": len(gens), "gen_scored": sum(1 for g in gens if g["score"] is not None),
        "gen_qualified": len(pool), "picked_gen": len(picks), "picked_real": len(rows) - len(picks),
        "real_ref_median": {k: round(float(np.median(ref[k])), 2) for k in ref},
        "picks": [{k: r[k] for k in ("file", "group", "score", "patch_px", "cover", "look_z")}
                  for r in picks],
    }
    (OUT / "demo-picks.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1),
                                         encoding="utf-8")
    print(f"[done] 入选 {len(picks)} 张生成 + {len(rows) - len(picks)} 帧真人 → "
          f"{OUT / '演示素材清单.csv'}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
