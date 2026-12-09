"""把真人 200–300px 档的样本**重放一遍部署链路**，看"真机比解码帧低 5 分"是不是普遍规律。

## 为什么需要这个

`tools/probe_band_real.py` 量到真人这一档 max +3.83（717 帧），但那是**解码视频的原生帧**，
没走客户端的预处理。真机日志里另有一组数（312 帧，max −1.24），差 5 分——因为客户端还有三道：

  a. 人脸短边 ≥150px 时做 USM（强度读 `configs/client.yaml` 的 `face_sharpen`，σ=1.2）
     ——**2026-12-09 `1bb6572` 起该值已置 0（演示期关锐化），所以现网只有 b、c 两道**
  b. 长边 > `max_width=384` 时 `INTER_AREA` 缩小
  c. JPEG q=80 编码再解码

这两组数对不上，就可能得出相反结论：按 +3.83 定阈值会把档位压到 4.4，
按 −1.24 定则 0.0 也够。所以必须**在同一批帧上**把三条链路都过一遍，做配对比较。

## 做法

对同一帧、同一个补丁，算三个分数：

    native  = analyze(patch)                      # 原生，等同于 probe_band_real
    deploy  = analyze(deploy_path(patch))         # [USM 若开] + 384 上限 + JPEG q80
    usm_only= analyze(usm(patch))                 # 只锐化，隔离出"锐化"的贡献

> 2026-12-09 起 `face_sharpen=0`，`deploy` 列 == "384+q80"，`usm_only` 列退化成 `native`。
> 要复现当年 +4.19 那种带锐化的旧数（已作废，仅作参照）：`--usm 0.8`。

三列配对写进 `out/band_deploy.csv`，再按视频/按人看 max 与中位。

用法：
    python tools\\band_deploy_replay.py
    python tools\\band_deploy_replay.py --band 200 300 --fps 2 --limit 400
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "server"))

from client.facedet import FaceDet  # noqa: E402
from server.core import spsl  # noqa: E402
from server.core.face import generated_head  # noqa: E402

VIDEO_DIRS = [
    ROOT.parent / "鉴真基线测试" / "视频" / "L0",
    ROOT.parent / "鉴真基线测试" / "视频" / "B",
    ROOT.parent / "鉴真基线测试" / "视频" / "R0",
]

# 与 configs/client.yaml 的 capture 段保持一致。
# **强度必须从配置读**：2026-12-09 的 `1bb6572` 把 `face_sharpen` 从 0.8 置 0（演示期），
# 这里若还硬编码 0.8，跑出来的"部署链路 +4.19"就是一条线上根本不存在的路径。
SHARPEN_SIGMA = 1.2
SHARPEN_MIN_FACE_PX = 150


def _cfg_sharpen() -> float:
    """读 `素材与源码/configs/client.yaml` 的 capture.face_sharpen，读不到就当 0（关）。"""
    p = ROOT / "configs" / "client.yaml"
    try:
        for line in p.read_text(encoding="utf-8").splitlines():
            m = re.match(r"\s*face_sharpen:\s*([0-9.]+)", line)
            if m:
                return float(m.group(1))
    except OSError:
        pass
    return 0.0


SHARPEN_AMOUNT = _cfg_sharpen()
MAX_WIDTH = 384
JPEG_QUALITY = 80


def videos() -> list[Path]:
    out: list[Path] = []
    for d in VIDEO_DIRS:
        if d.is_dir():
            out += sorted(d.glob("*.mp4"))
    return out


def usm(bgr: np.ndarray, amount: float = SHARPEN_AMOUNT) -> np.ndarray:
    """与 client/capture.py:571-573 完全一致。"""
    blur = cv2.GaussianBlur(bgr, (0, 0), SHARPEN_SIGMA)
    return cv2.addWeighted(bgr, 1.0 + amount, blur, -amount, 0)


def deploy_path(bgr: np.ndarray) -> np.ndarray:
    """USM（已在外层按闸门决定）→ 384 上限 → JPEG q80 往返。"""
    h, w = bgr.shape[:2]
    if w > MAX_WIDTH:
        scale = MAX_WIDTH / float(w)
        bgr = cv2.resize(bgr, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
    ok, enc = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), int(JPEG_QUALITY)])
    if not ok:
        return bgr
    return cv2.imdecode(enc, cv2.IMREAD_COLOR)


def score_of(patch: np.ndarray) -> float | None:
    g = generated_head.analyze(patch)
    s = g.get("score")
    return None if s is None else float(s)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--band", nargs=2, type=int, default=[200, 300])
    ap.add_argument("--fps", type=float, default=2.0)
    ap.add_argument("--limit", type=int, default=0, help="最多分析多少帧（0=不限）")
    ap.add_argument("--out", default=str(ROOT / "out" / "band_deploy.csv"))
    ap.add_argument("--usm", type=float, default=None,
                    help="强制锐化强度（默认读 configs/client.yaml，现为 0=关）")
    args = ap.parse_args()

    amount = float(args.usm) if args.usm is not None else SHARPEN_AMOUNT
    print(f"[cfg] face_sharpen = {amount:g}"
          f"{'（--usm 覆盖）' if args.usm is not None else '（configs/client.yaml）'}"
          f"，锐化臂{'停用' if amount <= 0 else '启用'}", flush=True)

    lo, hi = args.band
    generated_head.autoload("enforce")
    det = FaceDet(score_thr=0.6)

    rows: list[dict] = []
    for vp in videos():
        cap = cv2.VideoCapture(str(vp.resolve()))
        if not cap.isOpened():
            print(f"[skip] 打不开 {vp.name}", flush=True)
            continue
        fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
        step = max(1, int(round(fps / args.fps)))
        idx = 0
        hit = 0
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            if idx % step:
                idx += 1
                continue
            idx += 1
            boxes = det.detect(frame) or []
            if not boxes:
                continue
            x, y, w, h, _c = max(boxes, key=lambda b: b[2] * b[3])
            pad = int(max(w, h) * 0.22)
            x0, y0 = max(0, x - pad), max(0, y - pad)
            x1, y1 = min(frame.shape[1], x + w + pad), min(frame.shape[0], y + h + pad)
            patch = np.ascontiguousarray(frame[y0:y1, x0:x1])
            px = int(min(patch.shape[:2]))
            if not (lo <= px < hi):
                continue

            face_short = int(min(w, h))
            sharpened = amount > 0 and face_short >= SHARPEN_MIN_FACE_PX
            src = usm(patch, amount) if sharpened else patch

            native = score_of(patch)
            usm_only = score_of(src) if sharpened else native
            deploy = score_of(deploy_path(src))

            hit += 1
            rows.append({
                "video": vp.stem,
                "frame": idx - 1,
                "face_short": face_short,
                "patch_px": px,
                "lap_var": round(float(spsl.evidence(patch).get("lap_var") or 0.0), 1),
                "sharpened": int(sharpened),
                "score_native": native,
                "score_usm": usm_only,
                "score_deploy": deploy,
            })
            if args.limit and len(rows) >= args.limit:
                break
        cap.release()
        print(f"{vp.name}: {hit} 帧落在 [{lo},{hi})", flush=True)
        if args.limit and len(rows) >= args.limit:
            break

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    cols = ["video", "frame", "face_short", "patch_px", "lap_var", "sharpened",
            "score_native", "score_usm", "score_deploy"]
    with out.open("w", newline="", encoding="utf-8-sig") as f:
        wr = csv.DictWriter(f, fieldnames=cols)
        wr.writeheader()
        wr.writerows(rows)

    def stat(key: str) -> tuple[int, float, float, float]:
        vals = sorted(r[key] for r in rows if r.get(key) is not None)
        if not vals:
            return 0, 0.0, 0.0, 0.0
        n = len(vals)
        return n, vals[n // 2], vals[min(n - 1, int(0.99 * n))], vals[-1]

    print("-" * 78, flush=True)
    print(f"样本 {len(rows)} 帧（{len({r['video'] for r in rows})} 段视频）；"
          f"补丁 {min((r['patch_px'] for r in rows), default=0)}~"
          f"{max((r['patch_px'] for r in rows), default=0)}px；"
          f"被锐化 {sum(r['sharpened'] for r in rows)} 帧", flush=True)
    for key, label in (("score_native", "原生帧"), ("score_usm", "只锐化"), ("score_deploy", "部署链路")):
        n, med, p99, mx = stat(key)
        if not n:
            continue
        for t in (2.0, 3.83, 4.4, 5.05):
            over = sum(1 for r in rows if r.get(key) is not None and r[key] >= t)
            print(f"  {label:6s} n={n:4d} 中位 {med:+.2f}  p99 {p99:+.2f}  **max {mx:+.2f}**"
                  f"   ≥{t:+.2f}: {over}", flush=True)
        print("", flush=True)

    print("按视频看 max（原生 → 部署）：", flush=True)
    per: dict[str, list[float]] = {}
    for r in rows:
        if r["score_deploy"] is not None:
            per.setdefault(r["video"], []).append(r["score_deploy"])
    for name in sorted(per):
        dv = [r for r in rows if r["video"] == name and r["score_deploy"] is not None]
        mx_n = max(r["score_native"] for r in dv if r["score_native"] is not None)
        mx_d = max(v for v in per[name])
        print(f"  {name:34s} {mx_n:+7.2f} → {mx_d:+7.2f}", flush=True)
    print(f"明细 {out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
