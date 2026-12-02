"""拿 AI 人脸库的**原生分辨率原图**跑 GenD，和缩略图做配对对照（2 号要的 5 条验证）。

背景：之前那 24 张用的是镜像的 thumb（400×500，脸只有 152–217px），只能证明
"这个尺寸下模型没信号"。要判断"原生分辨率（脸 400–600px）有没有信号"必须原图。
镜像 `atom-kkk.github.io` 的 `assets/full/*.png` 是 404（没放），但**原站**
`ai-portrait-gallery.pages.dev` 有：`img/full/<id>.png`（1122×1402，约 1.9MB/张），
清单在 `data/images.js` 的 `window.GALLERY_IMAGES`。

做法：取 section=face 的前 N 个 id（按 id 排序，可复现），同时下 原图 与 thumb，
各自跑线上同口径（FaceDet 最大脸 → 脸+22% 补丁 → q90 → cascade），报 p75 与差值。

用法：python tools/probe_library_full.py --n 5
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import time
import urllib.request
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from client.facedet import FaceDet                      # noqa: E402
from tools.probe_fake_dist import face_patch, per_frame, post, read_key  # noqa: E402

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
ORIGIN = "https://ai-portrait-gallery.pages.dev/"
MIRROR = "https://atom-kkk.github.io/AI-Face-Resource-Library/"
OUT = ROOT.parent / "鉴真基线测试" / "结果"
CACHE = ROOT.parent / "_对话与产物" / "模型" / "genface_原图"
URL = "http://127.0.0.1:20091/api/v1/detect/cascade"


def get(url: str, retries: int = 4) -> bytes:
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": ORIGIN})
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read()
        except Exception as e:          # noqa: BLE001
            last = e
            time.sleep(0.4 * (i + 1))
    raise RuntimeError(f"{url} 下载失败：{last}")


def load_manifest() -> list[dict]:
    js = get(ORIGIN + "data/images.js").decode("utf-8", "replace")
    body = js[js.index("["): js.rindex("]") + 1]
    return json.loads(body)


def score(img: np.ndarray, det: FaceDet, key: str) -> tuple[float, int, float]:
    """返回 (p75, 人脸短边px, 补丁短边px)。"""
    best = None
    for x, y, w, h, s in det.detect(img):
        if best is None or w * h > best[2] * best[3]:
            best = (x, y, w, h, s)
    if not best:
        return float("nan"), 0, 0
    x, y, w, h, _ = best
    patch = face_patch(img, (x, y, w, h))
    if patch is None:
        return float("nan"), int(min(w, h)), 0
    pf = per_frame(post(URL, key, [patch]))
    if not pf:
        return float("nan"), int(min(w, h)), int(min(patch.shape[:2]))
    return float(np.percentile(pf, 75)), int(min(w, h)), int(min(patch.shape[:2]))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=5)
    args = ap.parse_args()

    CACHE.mkdir(parents=True, exist_ok=True)
    OUT.mkdir(parents=True, exist_ok=True)
    key = read_key()
    det = FaceDet()

    items = [x for x in load_manifest() if x.get("section") == "face"]
    items.sort(key=lambda x: x["id"])
    picked = items[: args.n]
    print(f"[清单] face 共 {len(items)} 张，取前 {len(picked)} 张（按 id 排序）")

    rows = []
    for it in picked:
        iid = it["id"]
        full_url = ORIGIN + it["full"]
        thumb_url = MIRROR + "assets/thumb/" + iid + ".webp"
        full_png = CACHE / f"{iid}_full.png"
        thumb_webp = CACHE / f"{iid}_thumb.webp"

        if not full_png.exists():
            full_png.write_bytes(get(full_url))
        if not thumb_webp.exists():
            thumb_webp.write_bytes(get(thumb_url))

        fimg = cv2.imdecode(np.frombuffer(full_png.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
        timg = cv2.imdecode(np.frombuffer(thumb_webp.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
        if fimg is None:
            print(f"  [跳过] {iid}：原图解不开")
            continue

        p_full, face_full, patch_full = score(fimg, det, key)
        p_thumb, face_thumb, _ = (score(timg, det, key) if timg is not None else (float("nan"), 0, 0))
        delta = (p_full - p_thumb) if not (np.isnan(p_full) or np.isnan(p_thumb)) else float("nan")
        print(f"  {iid}  原图 {fimg.shape[1]}x{fimg.shape[0]} 人脸 {face_full}px p75 {p_full:.4f} | "
              f"thumb 人脸 {face_thumb}px p75 {p_thumb:.4f} | Δ {delta:+.4f}")
        rows.append({
            "id": iid, "full_w": fimg.shape[1], "full_h": fimg.shape[0],
            "face_px_full": face_full, "patch_px_full": patch_full, "p75_full": round(p_full, 4),
            "face_px_thumb": face_thumb, "p75_thumb": round(p_thumb, 4),
            "delta": round(delta, 4) if delta == delta else "",
        })

    if rows:
        csv_path = OUT / "生成人像-原图对照.csv"
        with csv_path.open("w", newline="", encoding="utf-8-sig") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
        pf = [r["p75_full"] for r in rows if r["p75_full"] == r["p75_full"]]
        pt = [r["p75_thumb"] for r in rows if r["p75_thumb"] == r["p75_thumb"]]
        if pf:
            print(f"\n[汇总] 原图 p75 中位 {np.median(pf):.4f}（{min(pf):.4f}~{max(pf):.4f}）"
                  + (f"；thumb 中位 {np.median(pt):.4f}；平均 Δ {np.mean([r['delta'] for r in rows if r['delta'] != '']):+.4f}"
                     if pt else ""))
        print(f"[写出] {csv_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
