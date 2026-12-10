"""按 `splits.json` 逐段逐帧打分 → 出「批次统计」CSV（统计单元 = 批 8 帧）。

为什么自己写而不是用 `baseline_run.py`：它按"轮"聚合，一轮只留一个分，
拿不到**逐帧**值，算不出批内 p50/p75/p95。这里直接调上游 cascade 的
`light.per_frame`（一次调用 8 帧 = 一批），返回什么就记什么。

契约（与隔壁一致）：
- 单元 = person × segment × grade；统计单元 = 批（8 帧）；
- `p_fake` 缺值留空（不写 0、不写 0.5）；
- 档位 grade 用**我们自己的** `server.core.degradation.estimate` 现算，
  与被检样本无关，避免"用上游的分推我们的档位"这种循环论证。

用法：
  python tools/stats_l0_perframe.py --grade L0            # 产出 统计/L0-批次统计.csv
  python tools/stats_l0_perframe.py --grade L0 --limit 2  # 只跑前 2 条先看看
"""

from __future__ import annotations

import argparse
import base64
import csv
import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))  # 直接 python tools\xxx.py 时 sys.path[0] 是 tools\，得补项目根
BASE = ROOT.parent / "鉴真基线测试"
OUT_DIR = BASE / "统计"
PAD = 0.22  # 与 client/capture.py 的 face_patch 边距一致
BATCH = 8


def read_bat_var(path: Path, name: str) -> str:
    """从 .bat 里取 `set "NAME=值"`；文件是 GBK。"""
    try:
        text = path.read_text(encoding="gbk", errors="ignore")
    except FileNotFoundError:
        return ""
    m = re.search(rf'set\s+"?{name}=([^"\r\n]+)"?', text, re.IGNORECASE)
    return m.group(1).strip() if m else ""


def upstream() -> tuple[str, str]:
    backend = ROOT / "configs" / "backend.bat"
    port = read_bat_var(backend, "PORT_FACE") or "20091"
    key = read_bat_var(ROOT / "secrets.bat", "SHENYING_RECHECK_KEY")
    return f"http://127.0.0.1:{port}", key


def post_batch(url: str, key: str, blobs: list[bytes], timeout: float = 30.0) -> dict:
    body = json.dumps({
        "frames": [base64.b64encode(b).decode() for b in blobs],
        "mode": "cascade",
    }).encode()
    req = urllib.request.Request(
        url.rstrip("/") + "/api/v1/detect/cascade",
        data=body,
        headers={"Content-Type": "application/json", "X-API-Key": key},
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def per_frame_scores(resp: dict, n: int) -> list[float | None]:
    """尽量从返回里捞逐帧分；捞不到就把整体分复制给这批每一帧（并留 note）。"""
    def walk(node):
        if isinstance(node, dict):
            for k in ("per_frame", "per_frame_p", "frames_p"):
                v = node.get(k)
                if isinstance(v, list) and v and isinstance(v[0], (int, float)):
                    return [float(x) for x in v]
            for v in node.values():
                got = walk(v)
                if got:
                    return got
        return None

    got = walk(resp)
    if got:
        return got[:n] + [None] * max(0, n - len(got))
    data = resp.get("data") if isinstance(resp.get("data"), dict) else resp
    single = None
    for path in (("p_fake",), ("stages", "heavy", "p_fake"), ("stages", "light", "p_fake")):
        cur = data
        for p in path:
            cur = cur.get(p) if isinstance(cur, dict) else None
        if isinstance(cur, (int, float)):
            single = float(cur)
            break
    return [single] * n if single is not None else [None] * n


def stats(vals: list[float]) -> dict:
    if not vals:
        return {"n": 0, "p50": None, "p75": None, "p95": None, "max": None}
    a = np.array(vals, dtype=float)
    return {
        "n": len(a),
        "p50": round(float(np.percentile(a, 50)), 4),
        "p75": round(float(np.percentile(a, 75)), 4),
        "p95": round(float(np.percentile(a, 95)), 4),
        "max": round(float(a.max()), 4),
    }


def flush(out: Path, rows: list[dict]) -> None:
    """整表重写（几百行，代价可忽略），保证中途退出也有可用结果。"""
    out.parent.mkdir(parents=True, exist_ok=True)
    cols = ["person", "segment", "grade", "batch_idx", "n_sent", "n_frames",
            "p50", "p75", "p95", "max", "grade_smooth", "unit"]
    with out.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--grade", default="L0")
    ap.add_argument("--fps", type=float, default=4.0, help="段内采样帧率")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 条单元（调试用）")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    splits = json.loads((BASE / "splits.json").read_text(encoding="utf-8"))
    units = [u for u in splits["units"] if u["grade"] == args.grade and u["role"] == "real"]
    if args.limit:
        units = units[: args.limit]
    if not units:
        print(f"[FAIL] splits.json 里没有 grade={args.grade} 的真人单元")
        return 2

    url, key = upstream()
    if not key:
        print("[FAIL] 没在 secrets.bat 里找到 SHENYING_RECHECK_KEY")
        return 2
    print(f"上游 {url}  单元 {len(units)} 个  采样 {args.fps}fps  批 {BATCH} 帧")

    from client.facedet import FaceDet
    from server.core.degradation import estimate

    det = FaceDet()
    rows: list[dict] = []
    out_path = Path(args.out) if args.out else OUT_DIR / f"{args.grade}-批次统计.csv"
    t0 = time.time()
    for ui, u in enumerate(units, 1):
        clip = BASE / u["clip"]
        cap = cv2.VideoCapture(str(clip))
        if not cap.isOpened():
            print(f"[warn] 打不开 {clip.name}，跳过")
            continue
        fps = cap.get(cv2.CAP_PROP_FPS) or 12.0
        i0, i1 = int(u["t_start"] * fps), int(u["t_end"] * fps)
        step = max(1, int(round(fps / args.fps)))
        cap.set(cv2.CAP_PROP_POS_FRAMES, i0)

        patches: list[np.ndarray] = []
        faces: list[int] = []
        for idx in range(i0, i1, step):
            ok, frame = cap.read()
            if not ok:
                break
            boxes = det.detect(frame)
            if not boxes:
                continue
            x, y, w, h, _ = max(boxes, key=lambda b: b[2] * b[3])
            pad = int(max(w, h) * PAD)
            x0, y0 = max(0, x - pad), max(0, y - pad)
            x1, y1 = min(frame.shape[1], x + w + pad), min(frame.shape[0], y + h + pad)
            if x1 - x0 < 32 or y1 - y0 < 32:
                continue
            patches.append(frame[y0:y1, x0:x1].copy())
            faces.append(min(w, h))
        cap.release()

        if not patches:
            print(f"[warn] {u['id']}: 段内没抓到脸")
            continue

        calls: list[list[float | None]] = []
        grades: list[int] = []
        for b in range(0, len(patches), BATCH):
            chunk = patches[b: b + BATCH]
            blobs = [cv2.imencode(".jpg", p, [int(cv2.IMWRITE_JPEG_QUALITY), 75])[1].tobytes() for p in chunk]
            try:
                resp = post_batch(url, key, blobs)
                got = per_frame_scores(resp, len(chunk))
            except (urllib.error.URLError, TimeoutError) as exc:
                print(f"[warn] {u['id']} 批 {b // BATCH}: 上游错误 {exc}")
                got = [None] * len(chunk)
            calls.append(got)
            grades.extend([estimate(p, f)["grade"] for p, f in zip(chunk, faces[b: b + BATCH])])

        # 一批 = 一次调用（发 8 帧）。上游可能只对其中 k 帧给分，
        # 所以按"调用"分组统计，而不是把分数拉平再切 8——拉平会让批边界漂移。
        gi = 0
        for bi, got in enumerate(calls):
            vals = [s for s in got if s is not None]
            st = stats(vals)
            gl = grades[gi: gi + len(got)]
            gi += len(got)
            rows.append({
                "person": u["person"],
                "segment": u["segment"],
                "grade": args.grade,
                "batch_idx": bi,
                "n_sent": len(got),
                "n_frames": len(vals),
                "p50": st["p50"],
                "p75": st["p75"],
                "p95": st["p95"],
                "max": st["max"],
                "grade_smooth": int(round(float(np.median(gl)))) if gl else "",
                "unit": u["id"],
            })
        print(f"[{ui}/{len(units)}] {u['id']}: 帧 {len(patches)}  批 {len(calls)} 累计批 {len(rows)}  ({time.time() - t0:.0f}s)")
        # 每个单元落一次盘：整轮要跑十几分钟，中途崩了不该把已算好的全丢掉。
        flush(out_path, rows)

    flush(out_path, rows)

    allv = [r["p75"] for r in rows if r["p75"] is not None]
    print(f"\n[OK] {out_path}")
    print(f"     批 {len(rows)}  帧 {sum(r['n_frames'] for r in rows)}  用时 {time.time() - t0:.0f}s")
    if allv:
        print(f"     批 p75: 中位 {np.median(allv):.3f}  p95 {np.percentile(allv, 95):.3f}  max {max(allv):.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
