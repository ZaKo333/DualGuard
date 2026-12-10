# -*- coding: utf-8 -*-
"""假样本分布：按工具分层算 GenD 的 `p_fake_patch`（阶段 0 的第一张表）。

为什么单独写一个脚本而不复用 `baseline_run.py`：
  1. `baseline_run` 走的是"整段按 fps 抽帧 → 每 8 帧一批"，247 条要跑 40 分钟；
     这里要的是**分布的形状**，每段取 8 帧足够，2 分钟能出初版。
  2. 需要按 `工具` 分组（A_换脸 / B_换口型 / ...），`baseline_run` 的分组键是目录名，
     而这里的目录是两层嵌套。

口径与线上严格一致（见 `client/capture.py::face_patch`）：
  人脸框 → 四周各扩 `int(max(fw, fh) * 0.22)` → 裁原生分辨率 → JPEG q90 → 送上游。
不缩放、不拼图：早期"整块 ROI 缩到 384 宽 + q75"把 AI 分从 0.77 压到 0.23，方向都反了。

用法：
  python tools\\probe_fake_dist.py --per-tool 8            # 每工具抽 8 条
  python tools\\probe_fake_dist.py --per-tool 8 --all      # 全量（慢）
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import sys
import urllib.request
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from client.facedet import FaceDet  # noqa: E402

BASE = ROOT.parent / "鉴真基线测试"
FAKE_DIR = BASE / "视频" / "AI视频"
OUT = BASE / "结果" / "假样本分布.csv"
PAD = 0.22


def read_key() -> str:
    txt = io.open(ROOT / "secrets.bat", encoding="gbk", errors="ignore").read()
    m = re.search(r"SHENYING_RECHECK_KEY\s*=\s*([^\s\"&]+)", txt)
    return m.group(1) if m else ""


def face_patch(img: np.ndarray, box) -> np.ndarray | None:
    h, w = img.shape[:2]
    x, y, fw, fh = box[:4]
    pad = int(round(max(fw, fh) * PAD))
    x0, y0 = max(0, int(x) - pad), max(0, int(y) - pad)
    x1, y1 = min(w, int(x + fw) + pad), min(h, int(y + fh) + pad)
    if x1 - x0 < 32 or y1 - y0 < 32:
        return None
    return img[y0:y1, x0:x1]


def post(url: str, key: str, frames: list[np.ndarray]) -> dict:
    payload = {"frames": [], "mode": "cascade"}
    for f in frames:
        ok, buf = cv2.imencode(".jpg", f, [int(cv2.IMWRITE_JPEG_QUALITY), 90])
        if ok:
            import base64
            payload["frames"].append(base64.b64encode(buf.tobytes()).decode())
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "X-API-Key": key})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.load(r)


def per_frame(resp: dict) -> list[float]:
    out: list[float] = []
    stages = (resp.get("data") or {}).get("stages") or {}
    for name in ("heavy", "light"):
        st = stages.get(name) or {}
        out += [float(v) for v in (st.get("per_frame") or []) if v is not None]
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--per-tool", type=int, default=8)
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--url", default="http://127.0.0.1:20091/api/v1/detect/cascade")
    ap.add_argument("--fps", type=float, default=2.0)
    # 默认写固定文件名；全量跑时用 --out 另存，别把之前 82 条的初版覆盖掉
    ap.add_argument("--out", default=str(OUT))
    args = ap.parse_args()
    out_path = Path(args.out)

    key = read_key()
    if not key:
        print("[FAIL] secrets.bat 里没有 SHENYING_RECHECK_KEY")
        return 2
    det = FaceDet()
    clips: list[Path] = sorted(FAKE_DIR.rglob("*.mp4"))
    if not clips:
        print(f"[FAIL] {FAKE_DIR} 下没有 mp4")
        return 2
    by_tool: dict[str, list[Path]] = {}
    for p in clips:
        tool = p.parent.name if p.parent.name != "AI视频" else p.stem.split("_")[0]
        by_tool.setdefault(tool, []).append(p)
    print(f"共 {len(clips)} 条，工具分组 {len(by_tool)}："
          + "、".join(f"{k}={len(v)}" for k, v in by_tool.items()))

    OUT.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    for tool, items in sorted(by_tool.items()):
        pick = items if args.all else items[: args.per_tool]
        for p in pick:
            cap = cv2.VideoCapture(str(p))
            fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
            step = max(1, int(round(fps / args.fps)))
            frames, idx = [], 0
            while len(frames) < 8:
                ok, img = cap.read()
                if not ok:
                    break
                if idx % step == 0:
                    faces = det.detect(img)
                    if faces:
                        big = max(faces, key=lambda b: b[2] * b[3])
                        patch = face_patch(img, big)
                        if patch is not None:
                            frames.append((patch, min(big[2], big[3])))
                idx += 1
            cap.release()
            if not frames:
                print(f"  [skip] {p.name}: 无脸")
                continue
            try:
                resp = post(args.url, key, [f for f, _ in frames])
            except Exception as e:                       # noqa: BLE001
                print(f"  [fail] {p.name}: {type(e).__name__} {e}")
                continue
            vals = per_frame(resp)
            if not vals:
                print(f"  [skip] {p.name}: 上游没给分（{resp.get('msg')}）")
                continue
            arr = np.array(vals, dtype=float)
            row = {
                "file": p.name, "tool": tool,
                "person": (re.search(r"p\d{2}", p.name) or [""])[0] if re.search(r"p\d{2}", p.name) else "",
                "frames": len(arr), "face_px": int(np.median([f for _, f in frames])),
                "p50": round(float(np.percentile(arr, 50)), 4),
                "p75": round(float(np.percentile(arr, 75)), 4),
                "p95": round(float(np.percentile(arr, 95)), 4),
            }
            rows.append(row)
            print(f"  {tool:<10} {p.name:<28} n={row['frames']} "
                  f"face={row['face_px']}px p50={row['p50']:.3f} p75={row['p75']:.3f}")

    if rows:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with out_path.open("w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        print(f"\n[ok] {len(rows)} 条 → {out_path}")
        print("\n按工具汇总（p75）：")
        for tool in sorted({r["tool"] for r in rows}):
            v = sorted(r["p75"] for r in rows if r["tool"] == tool)
            print(f"  {tool:<12} n={len(v):>2} 中位 {v[len(v)//2]:.3f} "
                  f"区间 {v[0]:.3f}~{v[-1]:.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
