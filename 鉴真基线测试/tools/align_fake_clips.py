# -*- coding: utf-8 -*-
"""给假样本补 segment / clip_start_s（人脸框轨迹对齐，只读源视频）

为什么不用画面/背景特征：L0 是室内固定机位，背景几乎不动，抹掉人脸后
整帧灰度特征的时序方差接近 0 —— 任何偏移都能"匹配"上（实测 score 0.9998
但偏移全错，且峰与次峰只差 0.0002）。

为什么用人脸框轨迹（中心 x/y + log 宽高）：
  · dlc / lip 类换脸与口型重绘**直接沿用驱动视频的头部运动** → 轨迹一致；
  · LivePortrait 类重演也是拿同一条驱动视频重演 → 轨迹接近；
  · 只有嘴部像素被改，人脸框本身不变。
实测在 FF 组（脸、声都被换，最难）上 8/8 命中文件名里自带的段号。

判据说明：轨迹是平滑信号，互相关峰很宽，所以**不用"峰-次峰"当置信度**
（实测次峰常常只低 0.008），只用「峰值 r」+「峰是否落在某个 28s 段内」
两件事；段级随机命中率约 28/135 ≈ 21%，而实测 197 条带标签样本的命中率
就是方法的置信度。

用法：
  python align_fake_clips.py                     # 全部 247 条 → 结果\验收\align.csv
  python align_fake_clips.py --limit 8 --verbose # 冒烟，打印每条判定
  python align_fake_clips.py --step 2            # 跟踪时跳帧（快一倍，精度略降）
"""
from __future__ import annotations

import argparse
import csv
import json
import pathlib
import shutil
import sys
import tempfile
import time

import cv2
import numpy as np

WS = pathlib.Path(__file__).resolve().parents[2]
VID = WS / "鉴真基线测试" / "视频"
L0_DIR = VID / "L0"
INBOX = VID / "AI视频" / "AI视频" / "inbox"
OUT_DIR = WS / "鉴真基线测试" / "结果" / "验收"
MODEL = WS / "素材与源码" / "models" / "yunet.onnx"

FPS_L0 = 12.0
DET_W = 640                 # 检测前把帧缩到这个宽度（脸仍 ~150px，速度快 3 倍）
SCORE_MIN = 0.12            # 峰值 r 低于此视为不可信
SEG_TOL_S = 0.6             # 判定"落在段内"的边界容差


def _yunet_path() -> str:
    """YuNet 模型复制到 ASCII 临时路径：中文路径会让 FaceDetectorYN_create 静默失败"""
    if not MODEL.exists():
        raise SystemExit(f"缺模型：{MODEL}")
    dst = pathlib.Path(tempfile.gettempdir()) / "align_yunet.onnx"
    if not dst.exists() or dst.stat().st_size != MODEL.stat().st_size:
        shutil.copyfile(MODEL, dst)
    return str(dst)


_MODEL_PATH = _yunet_path()


def track(path: pathlib.Path, step: int = 1) -> tuple[np.ndarray, int, float]:
    """返回 (N,6) 特征：[cx, cy, log bw, log bh, mouth_mot, face_mot]，总帧数，fps

    前 4 维是头部位置/尺度；后 2 维是嘴部与整脸的帧间运动能量。
    为什么要后 2 维：L0 是固定机位、被拍者常坐着不动，**位置轨迹在静止段上
    没有信息**（实测归一化互相关被噪声主导，r≈0.3 且判到错段）；嘴部运动是
    说话驱动的，静止时仍有强时序结构，实测把 p06-s4 的 r 从 0.324 提到 0.745
    并判对段。
    """
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        raise RuntimeError(f"打不开 {path}")
    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 0)
    scale = DET_W / w if w > DET_W else 1.0
    dw, dh = int(w * scale), int(h * scale)
    det = cv2.FaceDetectorYN.create(_MODEL_PATH, "", (dw, dh), 0.6, 0.3, 5000)
    rows, idx = [], 0
    prev_gray = None
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        if idx % step == 0:
            img = cv2.resize(frame, (dw, dh), interpolation=cv2.INTER_AREA) if scale != 1.0 else frame
            _, faces = det.detect(img)
            if faces is not None and len(faces):
                f = faces[np.argmax(faces[:, 2] * faces[:, 3])]
                x, y, bw, bh = f[:4]
                x, y, bw, bh = x / scale, y / scale, bw / scale, bh / scale
                mouth = face = 0.0
                if prev_gray is not None:
                    x0, y0 = int(max(0, x)), int(max(0, y))
                    x1, y1 = int(min(w, x + bw)), int(min(h, y + bh))
                    if x1 - x0 > 8 and y1 - y0 > 8:
                        cur = gray[y0:y1, x0:x1].astype(np.int16)
                        pre = prev_gray[y0:y1, x0:x1].astype(np.int16)
                        face = float(np.mean(np.abs(cur - pre)))
                        my0 = int(y0 + (y1 - y0) * 0.58)
                        cm = gray[my0:y1, x0:x1]
                        pm = prev_gray[my0:y1, x0:x1]
                        if cm.size:
                            mouth = float(np.mean(np.abs(cm.astype(np.int16) - pm.astype(np.int16))))
                rows.append([x + bw / 2, y + bh / 2, np.log(max(bw, 1.0)),
                             np.log(max(bh, 1.0)), mouth, face])
            else:
                rows.append([np.nan] * 6)
        prev_gray = gray
        idx += 1
    cap.release()
    a = np.array(rows, np.float32) if rows else np.zeros((0, 6), np.float32)
    for c in range(6):
        col = a[:, c]
        bad = np.isnan(col)
        if bad.all():
            col[:] = 0.0
        elif bad.any():
            good = ~bad
            col[bad] = np.interp(np.flatnonzero(bad), np.flatnonzero(good), col[good])
        a[:, c] = col
    return a, idx, fps


def align(ref: np.ndarray, clip: np.ndarray, dims=(0, 1, 2, 3)) -> np.ndarray:
    """逐维归一化互相关后取平均，返回每个偏移的 r"""
    n, m = len(ref), len(clip)
    if n < m or m < 8:
        return np.zeros(0, np.float32)
    L = 1
    while L < n + m:
        L <<= 1
    acc = np.zeros(n - m + 1, np.float64)
    used = 0
    for c in dims:
        a = ref[:, c] - ref[:, c].mean()
        b = clip[:, c] - clip[:, c].mean()
        nb = float(np.linalg.norm(b))
        if nb < 1e-6:
            continue
        r = np.fft.irfft(np.fft.rfft(a, L) * np.conj(np.fft.rfft(b, L)), L)[: n - m + 1]
        win = np.sqrt(np.convolve(a ** 2, np.ones(m), "valid"))
        acc += r / np.maximum(nb * win, 1e-9)
        used += 1
    return (acc / max(used, 1)).astype(np.float32)


def resample(tr: np.ndarray, step: float) -> np.ndarray:
    """按 step 重新采样，使样本间隔等于 L0 的帧间隔（纠正放慢 5.4% 造成的拉伸）"""
    n = len(tr)
    if abs(step - 1.0) < 1e-4 or n < 4:
        return tr
    m = int(np.floor((n - 1) / step)) + 1
    idx = np.arange(m) * step
    out = np.empty((m, tr.shape[1]), np.float32)
    for c in range(tr.shape[1]):
        out[:, c] = np.interp(idx, np.arange(n), tr[:, c])
    return out


def seg_window(segs: list[dict], seg: str) -> tuple[int, int]:
    """段名 → 参考帧区间 [lo, hi)"""
    for s in segs:
        if f"s{s['index']}" == seg:
            return int(s["start_s"] * FPS_L0), int(s["end_s"] * FPS_L0)
    return -1, -1


def seg_of_frame(segs: list[dict], frame_idx: int) -> tuple[str, float]:
    t = frame_idx / FPS_L0
    for s in segs:
        if s["start_s"] - SEG_TOL_S <= t < s["end_s"] + SEG_TOL_S:
            return f"s{s['index']}", t - s["start_s"]
    return "", float("nan")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--step", type=int, default=1)
    ap.add_argument("--out", default=str(OUT_DIR / "align.csv"))
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--groups", default="FR,RF,FF")
    ap.add_argument("--only-list", default="", help="只跑列表里的文件名（每行一个）")
    ap.add_argument("--constrained", action="store_true",
                    help="逐段约束搜索：每个段的合法起点区间内取峰值，再比段间 r")
    args = ap.parse_args()

    OUT_DIR.mkdir(parents=True, exist_ok=True)

    refs: dict[str, dict] = {}
    t0 = time.time()
    for mp4 in sorted(L0_DIR.glob("L0-real--*.mp4")):
        person = mp4.stem.rsplit("-", 1)[-1]
        json_path = mp4.with_suffix(".json")
        segs = []
        if json_path.exists():
            segs = json.loads(json_path.read_text(encoding="utf-8")).get("segments") or []
        tr, n, fps = track(mp4, step=args.step)
        refs[person] = {"tr": tr, "frames": n, "fps": fps, "segs": segs}
        print(f"[ref] {person}: {len(tr)} 采样帧 / 共 {n} 帧 fps={fps:.2f} 段={len(segs)}", flush=True)
    print(f"[ref] 用时 {time.time()-t0:.0f}s", flush=True)

    clips: list[tuple[str, pathlib.Path]] = []
    for g in args.groups.split(","):
        for mp4 in sorted((INBOX / g).glob("*.mp4")):
            clips.append((g, mp4))
    if args.limit:
        clips = clips[: args.limit]
    if args.only_list:
        keep = {ln.strip() for ln in open(args.only_list, encoding="utf-8") if ln.strip()}
        clips = [(g, p) for g, p in clips if p.name in keep]
    print(f"[plan] {len(clips)} 条待对齐\n", flush=True)

    rows = []
    t1 = time.time()
    for i, (group, mp4) in enumerate(clips, 1):
        parts = mp4.stem.split("-")
        person, tag, uid = parts[3], parts[4], parts[5]
        rec = {
            "orig_name": mp4.name, "group": group, "pair": person, "name_seg": tag,
            "segment": "", "clip_start_s": "", "offset_frames": "", "score": "",
            "frames": "", "fps": "", "stretch": "", "signal": "", "r_mot": "",
            "r_pos": "", "r_in_named": "", "status": "",
        }
        if person not in refs:
            rec["status"] = "no_reference"
            rows.append(rec)
            continue
        try:
            tr, n, fps = track(mp4, step=args.step)
        except Exception as exc:                       # noqa: BLE001
            rec["status"] = f"decode_fail:{exc}"
            rows.append(rec)
            continue
        rec["frames"], rec["fps"] = n, round(fps, 3)
        ref = refs[person]
        steps = [1.0]
        if fps and abs(fps - FPS_L0) > 0.05:
            base = fps / FPS_L0
            steps = [base * x for x in (0.996, 1.0, 1.004)]
        best_r, best_p, best_step, best_kind = -2.0, 0, 1.0, ""
        best_seg, best_off = "", float("nan")
        r_mot = r_pos = ""
        for st in steps:
            rs = resample(tr, st)
            for kind, dims in (("mot", (4, 5)), ("pos", (0, 1, 2, 3))):
                cc = align(ref["tr"], rs, dims)
                if cc.size == 0:
                    continue
                p = int(np.argmax(cc))
                r = float(cc[p])
                if abs(st - steps[0]) < 1e-9 or st == best_step:
                    rec["r_mot" if kind == "mot" else "r_pos"] = round(r, 4)
                if r > best_r:
                    best_r, best_p, best_step, best_kind = r, p, st, kind
                    best_seg, best_off = seg_of_frame(ref["segs"], p)
        if best_r <= -2.0:
            rec["status"] = "clip_longer_than_ref"
            rows.append(rec)
            continue
        p, best = best_p, best_r
        seg, off = best_seg, best_off
        rec.update({
            "segment": seg, "clip_start_s": round(off, 3) if off == off else "",
            "offset_frames": p, "score": round(best, 4), "stretch": round(best_step, 4),
            "signal": best_kind,
        })
        if tag not in ("", "x"):
            lo, hi = seg_window(ref["segs"], tag)
            if lo >= 0:
                cc = align(ref["tr"], resample(tr, best_step),
                           (4, 5) if best_kind == "mot" else (0, 1, 2, 3))[lo:hi]
                if cc.size:
                    rec["r_in_named"] = round(float(np.max(cc)), 4)
        if best < SCORE_MIN:
            rec["status"] = "low_score"
        elif not seg:
            rec["status"] = "outside_segment"
        elif tag not in ("", "x") and seg != tag:
            rec["status"] = "name_mismatch"
        else:
            rec["status"] = "ok"
        rows.append(rec)
        if args.verbose or i % 25 == 0 or i == len(clips):
            print(f"  [{i}/{len(clips)}] {mp4.name[:38]:40s} → {seg or '—':3s} "
                  f"off={rec['clip_start_s']!s:>7s} r={best:.3f} {rec['status']} "
                  f"({time.time()-t1:.0f}s)", flush=True)

    cols = list(rows[0].keys())
    with open(args.out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)

    print(f"\n写入 {args.out}：{len(rows)} 行，用时 {time.time()-t1:.0f}s")
    for st in ("ok", "name_mismatch", "outside_segment", "low_score", "no_reference"):
        n = sum(1 for r in rows if r["status"] == st)
        if n:
            print(f"  {st}: {n}")
    tagged = [r for r in rows if r["name_seg"] not in ("", "x") and r["segment"]]
    if tagged:
        hit = sum(1 for r in tagged if r["segment"] == r["name_seg"])
        print(f"\n【方法验证】带段号标签的 {len(tagged)} 条中命中 {hit} 条 "
              f"= {hit/len(tagged):.1%}（随机基线 20.7%）")
        bad = [r for r in tagged if r["segment"] != r["name_seg"]]
        for r in bad[:8]:
            print(f"    错: {r['orig_name']} 标签 {r['name_seg']} → 判 {r['segment']} "
                  f"off={r['clip_start_s']} r={r['score']} r_段内={r['r_in_named']} "
                  f"stretch={r['stretch']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
