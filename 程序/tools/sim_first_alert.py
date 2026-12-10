"""离线仿真：聚合参数怎么影响"首警"耗时。

不碰线上服务。做法：对一条假视频按 12fps 抽帧（与线上同口径：人脸+22% 原生补丁、
JPEG q80），逐帧问一次 GenD，得到一条"分数时间序列"；然后在这条序列上回放
当天线上真实的聚合链路：

    每 period 秒取最近 win 帧 → 批内 p75（或 max） → EMA(α)
    → EMA ≥ enter_p 连续 need 次 → level=high（首警）

period = max(recheck.interval_s, 单轮耗时)。单轮实测 p50 ≈ 3.6s。

用法：
    python tools\\sim_first_alert.py --video <mp4> --seconds 45 --fps 12
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

ENTER_P = 0.70
ROUND_S = 3.6          # 单轮耗时实测 p50


def _secret(name: str) -> str:
    """先从环境变量取，取不到就读 secrets.bat（gbk）。"""
    val = os.getenv(name, "")
    if val:
        return val
    import re

    path = ROOT / "secrets.bat"
    if not path.exists():
        return ""
    txt = path.read_text(encoding="gbk", errors="ignore")
    m = re.search(rf'set\s+"?{name}=([^\s"]+)', txt)
    return m.group(1) if m else ""


def scores_12fps(video: Path, seconds: float, fps: float) -> list[float]:
    """逐帧分数；带缓存（同一视频只算一次，改参数复盘用）。"""
    cache = ROOT / "out" / f"sim_scores_{video.stem}_{int(seconds)}s_{int(fps)}fps.csv"
    if cache.exists():
        vals = [float(x) for x in cache.read_text(encoding="utf-8").split() if x]
        print(f"[sim] 复用缓存 {cache.name}：{len(vals)} 帧")
        return vals

    from client.facedet import FaceDet
    from server.core.recheck import RemoteRecheck

    url = _secret("SHENYING_RECHECK_URL") or "http://127.0.0.1:20091/api/v1/detect/cascade"
    key = _secret("SHENYING_RECHECK_KEY")
    print(f"[sim] url={url} key={'***' if key else '空'}")
    rk = RemoteRecheck(url=url, key=key)
    det = FaceDet(score_thr=0.6)

    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        raise SystemExit(f"打不开视频: {video}")
    src = cap.get(cv2.CAP_PROP_FPS) or 30.0
    step = max(1, int(round(src / fps)))
    out: list[float] = []
    idx = 0
    while idx / src <= seconds:
        ok, img = cap.read()
        if not ok:
            break
        if idx % step == 0:
            faces = det.detect(img)
            if faces:
                x, y, w, h = max(faces, key=lambda b: b[2] * b[3])[:4]
                pad = int(max(w, h) * 0.22)
                x0, y0 = max(0, x - pad), max(0, y - pad)
                x1, y1 = min(img.shape[1], x + w + pad), min(img.shape[0], y + h + pad)
                patch = img[y0:y1, x0:x1]
                if min(patch.shape[:2]) >= 90:
                    ok2, buf = cv2.imencode(".jpg", patch, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
                    if ok2:
                        res = rk.analyze([buf.tobytes()], {"face_px": int(min(w, h))})
                        if res is not None and res.p_fake is not None:
                            out.append(float(res.p_fake))
        idx += 1
    cap.release()
    cache.write_text("\n".join(f"{v:.6f}" for v in out), encoding="utf-8")
    print(f"[sim] 分数已缓存 → {cache.name}（{len(out)} 帧）")
    return out


def first_alert(scores: list[float], fps: float, period: float, win: int,
                agg: str, alpha: float, need: int, median_m: int = 3) -> float | None:
    """按批回放，返回首警时刻（秒）。

    线上一共有三道聚合，这里全部复刻：
      ① 批内 p75（或 max）
      ② 会话层取最近 median_m 批的中位数（server/core/session.py::_smooth_face）
      ③ EMA(α) 平滑 + 连续 need 次命中
    """
    step = max(1, int(round(period * fps)))
    batches: list[float] = []
    ema = None
    hits = 0
    for i0 in range(win, len(scores) + 1, step):
        chunk = scores[i0 - win:i0]
        p = float(np.max(chunk)) if agg == "max" else float(np.percentile(chunk, 75))
        batches.append(p)
        if len(batches) < median_m:
            continue                      # ② 攒不够中位数就先不给结论
        p_smooth = float(np.median(batches[-median_m:]))
        ema = p_smooth if ema is None else alpha * p_smooth + (1 - alpha) * ema
        if ema >= ENTER_P:
            hits += 1
            if hits >= need:
                return round(i0 / fps + ROUND_S, 1)
        else:
            hits = 0
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--seconds", type=float, default=45.0)
    ap.add_argument("--fps", type=float, default=12.0)
    args = ap.parse_args()

    scores = scores_12fps(Path(args.video), args.seconds, args.fps)
    if not scores:
        print("没有拿到任何分数")
        return 2
    n = len(scores)
    print(f"逐帧 {n} 个：min {min(scores):.2f} / 中位 {np.median(scores):.2f} / max {max(scores):.2f}")
    print(f"前 24 个: {[round(s, 2) for s in scores[:24]]}")

    print(f"\n{'interval':>9} {'中位批':>7} {'聚合':>5} {'α':>5} {'need':>5}  首警")
    print("-" * 52)
    rows = []
    for interval in (8.0, 3.0):
        period = max(interval, ROUND_S)
        for median_m in (3, 2, 1):
            for agg in ("p75", "max"):
                for alpha in (0.35, 0.6):
                    for need in (3, 2):
                        t = first_alert(scores, args.fps, period, 6, agg, alpha, need, median_m)
                        rows.append((interval, median_m, agg, alpha, need, t))
                        print(f"{interval:>9.1f} {median_m:>7} {agg:>5} {alpha:>5.2f} "
                              f"{need:>5}  {'—' if t is None else f'{t:.1f}s'}")

    print("\n参照：线上实测 interval 8 → 57.4s、interval 3 → 27.6s（中位3 / p75 / α0.35 / need3）")
    ok = [r for r in rows if r[5] is not None]
    if ok:
        print("\n能进 13s 的组合：")
        for r in sorted(ok, key=lambda r: r[5]):
            if r[5] <= 13.0:
                print(f"  interval {r[0]} / 中位{r[1]} / {r[2]} / α{r[3]} / need{r[4]} → {r[5]:.1f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
