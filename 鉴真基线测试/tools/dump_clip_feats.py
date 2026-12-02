"""dump_clip_feats.py —— 从 v2 数据里抽帧、取 GenD 的 1024 维特征、存 npz

给"pair 差分线性探针"训练用。上游（服务端侧）要的 8 列 + 我加的 3 列。

为什么是 1024 维不是 768：实测 `gend.onnx` 的分类头是
`Gemm(weight[2,1024])` 接在 `/head/Div_output_0` 上，也就是 CLIP ViT-L/14
的 pooled 特征（hidden=1024），**不是** projection 的 768。所以特征维度按 1024 记。

配对方式（pair_key 是硬要求，配不上的帧直接丢）：
    fake 第 i 帧的时间点 t = i / 12.0 秒（v2 已把时间轴修正到 12.00fps）
    real 帧号 = round(clip_start_s * 12) + i        # clip_start_s 来自 align_v4.csv
两者共用 pair_key = f"{tool}::{body}::{seg}::{i}"，训练端按 pair_key 做差。

用法：
    python dump_clip_feats.py                       # 默认 FR + FF（人脸被动过的）
    python dump_clip_feats.py --groups FR FF RF --frames 8
    python dump_clip_feats.py --model <gend_feat.onnx> --out feats.npz
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import os
import shutil
import sys
import tempfile
from pathlib import Path

import cv2
import numpy as np
import onnxruntime as ort

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent                             # 鉴真基线测试/
PROJ = ROOT.parent                             # 项目根
V2 = ROOT / "视频" / "v2"
ALIGN = ROOT / "结果" / "验收" / "align_v4.csv"
DEFAULT_MODEL = ROOT / "结果" / "验收" / "gend_feat.onnx"
DEFAULT_OUT = ROOT / "结果" / "验收" / "clip_feats.npz"

TARGET_FPS = 12.0
SIZE = 224
MEAN = np.array([0.48145466, 0.4578275, 0.40821073], dtype=np.float32)
STD = np.array([0.26862954, 0.26130258, 0.27577711], dtype=np.float32)
FEAT_DIM = 1024

# 小脸不取特征（和线上 SMALL_FACE_PX 同口径）
TINY_FACE_PX = 90


def log(*a):
    print(*a, flush=True)


def ascii_path(src: Path, tag: str) -> str:
    """PyAV / ort 在 Windows 上对中文路径不稳，复制到 %TEMP% 再读。

    文件名必须带上**源路径的哈希**：只用 tag+pid 会让同一批里的所有文件
    复用第一个临时文件（曾因此让 7 个说话人拿到同一段音频、embedding 全等）。
    """
    s = str(src)
    if s.isascii():
        return s
    h = hashlib.md5(s.encode("utf-8")).hexdigest()[:10]
    dst = Path(tempfile.gettempdir()) / f"dg_{tag}_{h}{src.suffix}"
    if not dst.exists() or dst.stat().st_size != src.stat().st_size:
        shutil.copy2(src, dst)
    return str(dst)


def yunet_path() -> str:
    for cand in (V2.parents[1] / "models" / "yunet.onnx",
                 PROJ / "素材与源码" / "models" / "yunet.onnx"):
        if cand.exists():
            break
    else:
        raise SystemExit("找不到 yunet.onnx")
    return ascii_path(cand, "yunet")


class Detector:
    def __init__(self):
        self._d = None

    def box(self, bgr):
        h, w = bgr.shape[:2]
        if self._d is None:
            self._d = cv2.FaceDetectorYN_create(yunet_path(), "", (w, h), 0.6, 0.3, 5000)
        self._d.setInputSize((w, h))
        _, faces = self._d.detect(bgr)
        if faces is None or len(faces) == 0:
            return None
        f = max(faces, key=lambda r: float(r[2]) * float(r[3]))
        x, y, bw, bh = (float(v) for v in f[:4])
        return int(max(0, x)), int(max(0, y)), int(min(w - x, bw)), int(min(h - y, bh))


def crop_face(bgr, box, pad=0.22):
    if box is None:
        return None
    x, y, w, h = box
    px, py = int(w * pad), int(h * pad)
    x0, y0 = max(0, x - px), max(0, y - py)
    x1, y1 = min(bgr.shape[1], x + w + px), min(bgr.shape[0], y + h + py)
    if x1 - x0 < 16 or y1 - y0 < 16:
        return None
    return bgr[y0:y1, x0:x1]


def preprocess(crop_bgr):
    rgb = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2RGB)
    img = cv2.resize(rgb, (SIZE, SIZE), interpolation=cv2.INTER_CUBIC).astype(np.float32) / 255.0
    img = (img - MEAN) / STD
    return np.transpose(img, (2, 0, 1))


def quality_metrics(crop_bgr, prev_crop=None):
    """sharpness / edge_density / hf_energy / motion_energy，都在人脸裁剪上算。"""
    g = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2GRAY)
    sharp = float(cv2.Laplacian(g, cv2.CV_64F).var())
    edges = cv2.Canny(g, 60, 160)
    edge_density = float((edges > 0).mean())
    # 高频能量占比：径向谱里 f > 0.5*Nyquist 的能量比例
    f = np.fft.fftshift(np.abs(np.fft.fft2(g.astype(np.float32))))
    h, w = f.shape
    cy, cx = h // 2, w // 2
    yy, xx = np.ogrid[-cy:h - cy, -cx:w - cx]
    r = np.sqrt(yy ** 2 + xx ** 2)
    rmax = r.max()
    hi = f[r > 0.5 * rmax].sum()
    all_ = f.sum()
    hf_energy = float(hi / all_) if all_ > 0 else 0.0
    motion = 0.0
    if prev_crop is not None and prev_crop.shape == crop_bgr.shape:
        motion = float(np.abs(crop_bgr.astype(np.int16) - prev_crop.astype(np.int16)).mean())
    return sharp, edge_density, hf_energy, motion


def pick_frames(path: Path, idx_list, tag: str):
    """流式解码，只保留需要的帧号，返回 {frame_idx: BGR}。"""
    import av
    want = set(int(i) for i in idx_list)
    if not want:
        return {}
    out = {}
    last = max(want)
    with av.open(ascii_path(path, tag)) as c:
        for i, frame in enumerate(c.decode(video=0)):
            if i in want:
                out[i] = frame.to_ndarray(format="bgr24")
            if i >= last:
                break
    return out


def load_rows(groups):
    """读 v2 manifest + align_v4，返回 clip 表。"""
    man = V2 / "manifest_v2.csv"
    if not man.exists():
        raise SystemExit(f"缺 {man}，先跑 build_v2.py")
    align = {}
    if ALIGN.exists():
        with ALIGN.open(encoding="utf-8-sig", newline="") as fh:
            for r in csv.DictReader(fh):
                align[r["orig_name"]] = r
    rows = []
    with man.open(encoding="utf-8-sig", newline="") as fh:
        for r in csv.DictReader(fh):
            grp = r["file"].split("-")[0]
            if grp not in groups:
                continue
            a = align.get(r["file"]) or align.get(r["orig_name"], {})
            seg = (r.get("segment") or "").strip()
            start = (r.get("clip_start_s") or "").strip()
            if not start and a.get("clip_start_s"):
                start = a["clip_start_s"]
            if not start:
                log(f"[skip] {r['file']} 没有 clip_start_s")
                continue
            r["_start"] = float(start)
            r["_seg"] = seg or (a.get("segment") or "x")
            r["_grp"] = grp
            rows.append(r)
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--groups", nargs="+", default=["FR", "FF"])
    ap.add_argument("--frames", type=int, default=8)
    ap.add_argument("--model", default=str(DEFAULT_MODEL))
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--threads", type=int, default=6)
    args = ap.parse_args(argv)

    rows = load_rows(set(args.groups))
    if args.limit:
        rows = rows[: args.limit]
    log(f"待抽 {len(rows)} 条，每组 {args.frames} 帧，模型 {Path(args.model).name}")

    so = ort.SessionOptions()
    so.intra_op_num_threads = args.threads
    so.log_severity_level = 3
    sess = ort.InferenceSession(ascii_path(Path(args.model), "feat"), so,
                                providers=["CPUExecutionProvider"])
    det = Detector()
    name = sess.get_inputs()[0].name
    log("输出:", [(o.name, o.shape) for o in sess.get_outputs()])

    cols = {k: [] for k in
            ("unit_id", "person", "tool", "role", "frame_idx", "t", "face_px",
             "bitrate_kbps", "motion_energy", "sharpness", "edge_density",
             "hf_energy", "pair_key", "source_file", "l0_file", "seg", "clip_start_s",
     "n_frames", "source_kind")}
    feats, dropped_tiny, dropped_noface = [], 0, 0

    for n, r in enumerate(rows, 1):
        clip = V2 / r["_grp"] / r["file"]
        l0 = V2 / "L0" / Path(r["derived_from"]).name if r.get("derived_from") else None
        if l0 is not None and not l0.exists():
            log(f"[skip] {r['file']} 找不到 L0 {l0.name}")
            continue
        n_frames = int(round(float(r["duration_s"]) * TARGET_FPS))
        idxs = np.linspace(max(0, int(n_frames * 0.05)),
                           max(0, n_frames - 2), args.frames).astype(int).tolist()
        base = int(round(r["_start"] * TARGET_FPS))
        real_idx = [base + i for i in idxs]

        fk = pick_frames(clip, idxs, "c")
        rl = pick_frames(l0, real_idx, "l") if l0 is not None else {}
        if not fk:
            log(f"[skip] {r['file']} 解不出帧")
            continue

        prev_c, prev_r = None, None
        for k, i in enumerate(idxs):
            if i not in fk:
                continue
            bc = fk[i]
            bx = det.box(bc)
            crop = crop_face(bc, bx)
            if crop is None:
                dropped_noface += 1
                continue
            face_px = max(bx[2], bx[3])
            if face_px < TINY_FACE_PX:
                dropped_tiny += 1
                continue
            sharp, edge, hf, motion = quality_metrics(crop, prev_c)
            prev_c = crop
            tok = r.get("face_tool") or "na"
            pk = f"{r['file']}#{i}"
            v = sess.run(None, {name: preprocess(crop)[None].astype(np.float32)})
            feats.append(v[1][0].astype(np.float32))
            for key, val in (("unit_id", f"{r['person']}-{r['_seg']}"), ("person", r["person"]),
                             ("tool", tok), ("role", "fake"), ("frame_idx", i),
                             ("t", round(i / TARGET_FPS, 3)), ("face_px", face_px),
                             ("bitrate_kbps", r.get("bitrate_kbps", "")),
                             ("motion_energy", round(motion, 4)), ("sharpness", round(sharp, 2)),
                             ("edge_density", round(edge, 4)), ("hf_energy", round(hf, 6)),
                             ("pair_key", pk), ("source_file", r["file"]),
            ("seg", r["_seg"]), ("clip_start_s", r.get("clip_start_s", "")),
                             ("n_frames", n_frames), ("source_kind", "fake"),
                             ("l0_file", l0.name if l0 else "")):
                cols[key].append(val)

            # 配对真人帧
            if l0 is None or (base + i) not in rl:
                cols["pair_key"][-1] = ""      # 配不上就丢掉这一对
                feats.pop()
                for key in cols:
                    cols[key].pop()
                continue
            br = rl[base + i]
            bxr = det.box(br)
            crop_r = crop_face(br, bxr)
            if crop_r is None:
                cols["pair_key"][-1] = ""
                feats.pop()
                for key in cols:
                    cols[key].pop()
                continue
            sharp_r, edge_r, hf_r, motion_r = quality_metrics(crop_r, prev_r)
            prev_r = crop_r
            vr = sess.run(None, {name: preprocess(crop_r)[None].astype(np.float32)})
            feats.append(vr[1][0].astype(np.float32))
            for key, val in (("unit_id", f"{r['person']}-{r['_seg']}"), ("person", r["person"]),
                             ("tool", ""), ("role", "real"), ("frame_idx", base + i),
                             ("t", round((base + i) / TARGET_FPS, 3)),
                             ("face_px", max(bxr[2], bxr[3])),
                             ("bitrate_kbps", ""),
                             ("motion_energy", round(motion_r, 4)), ("sharpness", round(sharp_r, 2)),
                             ("edge_density", round(edge_r, 4)), ("hf_energy", round(hf_r, 6)),
                             ("pair_key", pk), ("source_file", l0.name),
        ("tool", tok), ("seg", r["_seg"]), ("clip_start_s", r.get("clip_start_s", "")),
                             ("n_frames", n_frames), ("source_kind", "real"),
                             ("l0_file", l0.name)):
                cols[key].append(val)

        if n % 10 == 0 or n == len(rows):
            log(f"[{n}/{len(rows)}] 已存 {len(feats)} 行（丢：无人脸 {dropped_noface} / 小脸 {dropped_tiny}）")

    if not feats:
        raise SystemExit("一行都没抽到")

    arr = {k: np.array(v, dtype=object) for k, v in cols.items()}
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(
        out,
        **{k: v for k, v in arr.items()},
        feat=np.stack(feats).astype(np.float32),
        feat_dim=np.array([FEAT_DIM]),
        note=np.array(["feat = gend.onnx /head/Div_output_0 (CLIP ViT-L/14 pooled, 1024d); "
                       "pair_key 相同的两行是一对 fake/real，训练端按 pair_key 做差"]),
    )
    log(f"\n完成 {len(feats)} 行 → {out}  ({out.stat().st_size/2**20:.1f} MB)")
    log(f"  配对唯一键 {len(set(arr['pair_key']))} 个；"
        f"fake {int((arr['role'] == 'fake').sum())} / real {int((arr['role'] == 'real').sum())}")


if __name__ == "__main__":
    sys.exit(main())
