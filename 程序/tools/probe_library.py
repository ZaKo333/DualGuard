"""抽一批「AI 模特人脸参考库」（CC0）的图，直接测 GenD 认不认。

用途只有一个：把「模型认不出 » 还是「链路把分数洗掉了」这两件事分开。
这批是干净的 AI 生成原图（1122×1402），不经过屏幕、相机、会议压缩——
如果连它们都判低，那是模型/语料问题；如果判得很高，那问题在链路。

用法：
    python tools/probe_library.py --n 24                 # 下载并测 24 张
    python tools/probe_library.py --n 24 --cache-only    # 只下载不测
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from client.facedet import FaceDet  # noqa: E402
from shared import imgio  # noqa: E402

BASE = "https://atom-kkk.github.io/AI-Face-Resource-Library/"
DATA = BASE + "assets/data.js"
THUMB = BASE + "assets/thumb/{id}.webp"
OUT = ROOT.parent / "鉴真基线测试" / "视频" / "LIB" / "thumbs"


def load_items() -> list[dict]:
    """从 data.js 里抠出条目（它是 `window.FACE_ITEMS = [{...}, ...]`）。"""
    raw = urllib.request.urlopen(DATA, timeout=60).read().decode("utf-8")
    start = raw.index("[", raw.index("FACE_ITEMS"))
    end = raw.index("];", start)
    items = json.loads(raw[start:end + 1])
    return items


def pick(items: list[dict], n: int) -> list[dict]:
    """按分区均匀取：先取正面人脸（s=0），不够再用造型。

    正面人脸才是我们关心的「对着摄像头的一张脸」，造型图角度杂、脸小。
    """
    faces = [it for it in items if it.get("s") == 0]
    faces.sort(key=lambda it: it["i"])          # 固定顺序 = 可复现
    return faces[:n]


def download(items: list[dict]) -> list[Path]:
    """逐张取缩略图。GitHub Pages 对连续请求会掐连接（WinError 10054），
    所以带重试 + 轻间隔；实在拿不到就跳过，不让一张图毁掉整批。"""
    import time

    OUT.mkdir(parents=True, exist_ok=True)
    paths = []
    for it in items:
        dst = OUT / (it["i"] + ".webp")
        if dst.exists() and dst.stat().st_size > 1000:
            paths.append(dst)
            continue
        url = THUMB.format(id=it["i"])
        for attempt in range(4):
            try:
                with urllib.request.urlopen(url, timeout=60) as r:
                    dst.write_bytes(r.read())
                paths.append(dst)
                break
            except Exception as e:                      # noqa: BLE001
                if attempt == 3:
                    print(f"[跳过] {it['i']} 下载失败：{type(e).__name__}")
                else:
                    time.sleep(0.6 * (attempt + 1))
        time.sleep(0.12)
    return paths


def _missing_placeholder(it: dict) -> dict:
    return {"id": it["i"], "w": it["w"], "h": it["h"], "face_px": 0, "p75": None}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=24)
    ap.add_argument("--cache-only", action="store_true")
    # probe_fake_dist.post() 要的是完整端点（它不会自己拼路径）；传基址会拿到 405。
    ap.add_argument("--url", default="http://127.0.0.1:20091/api/v1/detect/cascade")
    args = ap.parse_args()

    items = pick(load_items(), args.n)
    paths = download(items)
    print(f"[下载] {len(paths)} 张 → {OUT}")
    if args.cache_only:
        return 0

    sys.path.insert(0, str(ROOT / "tools"))
    from probe_fake_dist import face_patch, per_frame, post, read_key  # noqa: E402

    key = read_key()
    det = FaceDet()
    rows = []
    for it, p in zip(items, paths):
        img = imgio.imread(p)
        if img is None:
            print(f"[跳过] {p.name} 读不出来")
            continue
        faces = det.detect(img)
        if not faces:
            rows.append({"id": it["i"], "w": it["w"], "h": it["h"], "face_px": 0, "p75": None})
            continue
        x, y, w, h, score = max(faces, key=lambda f: f[2] * f[3])
        patch = face_patch(img, (x, y, w, h))
        if patch is None:
            rows.append({"id": it["i"], "w": it["w"], "h": it["h"], "face_px": 0, "p75": None})
            continue
        vals = sorted(per_frame(post(args.url, key, [patch])))
        p75 = float(np.percentile(vals, 75)) if vals else None
        face_px = int(min(w, h))
        rows.append({"id": it["i"], "w": it["w"], "h": it["h"],
                     "face_px": face_px, "p75": p75})
        print(f"  {it['i']}  原图 {it['w']}x{it['h']}  人脸 {face_px}px  p75={p75}")

    ok = [r["p75"] for r in rows if r["p75"] is not None]
    if ok:
        arr = np.array(ok)
        print(f"\n[汇总] n={len(ok)}  中位 {np.median(arr):.4f}  "
              f"p25 {np.percentile(arr, 25):.4f}  p75 {np.percentile(arr, 75):.4f}  "
              f"max {arr.max():.4f}  >=0.70 的 {int((arr >= 0.70).sum())}/{len(arr)}")
    out_csv = ROOT.parent / "鉴真基线测试" / "结果" / "库样本-GenD.csv"
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    with out_csv.open("w", encoding="utf-8-sig", newline="") as f:
        f.write("id,width,height,face_px,p75\n")
        for r in rows:
            p75 = "" if r["p75"] is None else f"{r['p75']:.4f}"
            f.write(f"{r['id']},{r['w']},{r['h']},{r['face_px']},{p75}\n")
    print(f"[写出] {out_csv}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
