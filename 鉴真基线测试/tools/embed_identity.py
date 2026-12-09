"""embed_identity.py —— 70 条 identity_mismatch 的身份一致性证据

产出两把尺子：
  face_emb_dist   ArcFace(w600k_r50) 512d 余弦距离 —— 画面这张脸像谁
  spk_emb_dist    3D-Speaker CAM++ 192d 余弦距离 —— 这段声音像谁

给每条样本算四个数：
  d_face_to_face_source / d_face_to_person       （应：前者小、后者大 → 换脸确实换成了 face_source）
  d_spk_to_voice_source / d_spk_to_person        （应：前者小、后者大 → 声音确实是 voice_source）

同时给出**同人正例分布**（同一个人不同段之间的距离），没有它这几个数没法定阈值。

模型（都在 `_对话与产物/模型/embed/`，共 193MB，不随仓库发布）：
  w600k_r50.onnx                 insightface buffalo_l 的 ArcFace R50，512d
  campplus_cn_en_common_200k.onnx 3D-Speaker CAM++，192d，输入 80 维 fbank

用法：
  python embed_identity.py --selftest        # 只用 L0 建参考、验同人/跨人距离
  python embed_identity.py                   # 加上 70 条 identity_mismatch
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import statistics as st
import sys
import tempfile
from pathlib import Path

import av
import cv2
import numpy as np
import onnxruntime as ort
import torch
from torchaudio.compliance import kaldi

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent                       # 鉴真基线测试/
PROJ = ROOT.parent
V2 = ROOT / "视频" / "v2"
L0_SRC = ROOT / "视频" / "L0"
F_DIR = ROOT / "视频" / "AI视频" / "AI视频" / "F_换脸换声"
EMB_DIR = PROJ / "_对话与产物" / "模型" / "embed"
OUT_DIR = ROOT / "结果" / "验收"

ARCFACE = EMB_DIR / "w600k_r50.onnx"
CAMPP = EMB_DIR / "campplus_cn_en_common_200k.onnx"

# ArcFace 112x112 的 5 点模板（insightface 标准）
TPL = np.array([[38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366],
                [41.5493, 92.3655], [70.7299, 92.2041]], dtype=np.float32)
SR = 16000
SEG_SPANS = [(10.0, 38.0), (44.0, 72.0), (78.0, 106.0), (112.0, 140.0)]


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


def face_sess():
    so = ort.SessionOptions()
    so.intra_op_num_threads = 4
    so.log_severity_level = 3
    return ort.InferenceSession(ascii_path(ARCFACE, "arc"), so, providers=["CPUExecutionProvider"])


def detector():
    for cand in (PROJ / "素材与源码" / "models" / "yunet.onnx",):
        if cand.exists():
            return cv2.FaceDetectorYN_create(ascii_path(cand, "yunet"), "", (640, 640), 0.6, 0.3, 5000)
    raise SystemExit("找不到 yunet.onnx")


def align_face(bgr, det, size=112):
    h, w = bgr.shape[:2]
    det.setInputSize((w, h))
    _, faces = det.detect(bgr)
    if faces is None or len(faces) == 0:
        return None
    f = max(faces, key=lambda r: float(r[2]) * float(r[3]))
    lmk = f[4:14].reshape(5, 2).astype(np.float32)
    M, _ = cv2.estimateAffinePartial2D(lmk, TPL, method=cv2.LMEDS)
    if M is None:
        return None
    return cv2.warpAffine(bgr, M, (size, size), borderValue=0.0)


def arcface(sess, face112):
    x = face112[:, :, ::-1].astype(np.float32)          # BGR → RGB
    x = (x - 127.5) / 127.5
    x = np.transpose(x, (2, 0, 1))[None]
    out = sess.run(None, {sess.get_inputs()[0].name: x})[0][0]
    n = np.linalg.norm(out)
    return out / n if n > 0 else out


def audio_16k(path: Path, start=None, end=None) -> np.ndarray:
    """解成 16k 单声道 float32 [-1,1]，可选时间窗。无音轨返回空数组。"""
    chunks = []
    with av.open(ascii_path(path, "a")) as c:
        if not c.streams.audio:
            log(f"[skip] 该段无音轨：{path.name}")
            return np.zeros(0, dtype=np.float32)
        stream = c.streams.audio[0]
        res = av.AudioResampler(format="flt", layout="mono", rate=SR)
        for frame in c.decode(stream):
            for fr in res.resample(frame):
                arr = fr.to_ndarray()
                if arr.ndim == 2:
                    arr = arr[0]
                chunks.append(arr.astype(np.float32))
        for fr in res.resample(None):
            arr = fr.to_ndarray()
            if arr.ndim == 2:
                arr = arr[0]
            chunks.append(arr.astype(np.float32))
    if not chunks:
        return np.zeros(0, dtype=np.float32)
    x = np.concatenate(chunks)
    if start is not None:
        a = int(start * SR)
        b = int(end * SR) if end is not None else len(x)
        x = x[a:b]
    return x


def campp_sess():
    so = ort.SessionOptions()
    so.intra_op_num_threads = 4
    so.log_severity_level = 3
    return ort.InferenceSession(ascii_path(CAMPP, "campp"), so, providers=["CPUExecutionProvider"])


def campp(sess, wave: np.ndarray):
    """CAM++ 192d。特征 = kaldi 80 维 fbank（25ms/10ms, dither=0）+ 句级 CMN。"""
    if wave.size < SR:
        return None
    w = torch.from_numpy(np.ascontiguousarray(wave.astype(np.float32) * 32768.0)).unsqueeze(0)
    feats = kaldi.fbank(w, num_mel_bins=80, sample_frequency=SR, dither=0.0,
                        energy_floor=0.0, frame_length=25, frame_shift=10)
    feats = feats - feats.mean(dim=0, keepdim=True)
    x = feats.numpy()[None].astype(np.float32)
    out = sess.run(None, {sess.get_inputs()[0].name: x})[0][0]
    n = float(np.linalg.norm(out))
    return out / n if n > 0 else out


def frames_at(path: Path, n=6, t0=None, t1=None):
    """取 n 帧。给了 t0/t1 就只在这个时间窗里均匀取（按段取脸必须用窗，
    否则同一条 L0 的 4 个"段"会抽到完全相同的帧、同人距离恒为 0）。"""
    import av as _av
    out = []
    with _av.open(ascii_path(path, "v")) as c:
        st = c.streams.video[0]
        fps = float(st.average_rate or 25)
        total = int(st.frames or 0)
        if t0 is not None:
            lo = int(max(0, t0) * fps)
            hi = int((t1 if t1 is not None else (total / fps if total else (t0 + 10))) * fps)
            if total:
                hi = min(hi, total - 2)
            want = {int(round(v)) for v in np.linspace(lo, max(lo, hi), n)}
        elif total:
            want = {int(total * f) for f in np.linspace(0.15, 0.85, n)}
        else:
            want = set()
        for i, fr in enumerate(c.decode(video=0)):
            if not want or i in want:
                out.append(fr.to_ndarray(format="bgr24"))
            if want and i > max(want):
                break
    return out


def clip_face_emb(sess, det, path: Path, n=6, t0=None, t1=None):
    embs = []
    for bgr in frames_at(path, n, t0, t1):
        f112 = align_face(bgr, det)
        if f112 is not None:
            embs.append(arcface(sess, f112))
    if not embs:
        return None
    v = np.mean(embs, axis=0)
    return v / (np.linalg.norm(v) + 1e-9)


def clip_spk_emb(ext, path: Path, start=None, end=None):
    w = audio_16k(path, start, end)
    return campp(ext, w)


def cos_dist(a, b):
    if a is None or b is None:
        return None
    return float(1.0 - np.dot(a, b))


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--out", default=str(OUT_DIR / "identity_emb.csv"))
    ap.add_argument("--json", default=str(OUT_DIR / "identity_emb_summary.json"))
    args = ap.parse_args(argv)

    for p in (ARCFACE, CAMPP):
        if not p.exists():
            raise SystemExit(f"缺模型 {p}")
    sess = face_sess()
    det = detector()
    ext = campp_sess()

    # ---------- 建参考：每个 L0 人的每一段 ----------
    refs = {}          # person -> [(seg, face_emb, spk_emb)]
    for mp4 in sorted(L0_SRC.glob("L0-*.mp4")):
        m = re.search(r"-(p\d{2})", mp4.name)
        if not m:
            continue
        person = m.group(1)
        wav = mp4.with_suffix(".wav")
        src = wav if wav.exists() else mp4
        item = []
        for si, (a, b) in enumerate(SEG_SPANS, 1):
            fe = clip_face_emb(sess, det, mp4, n=4, t0=a, t1=b)
            se = clip_spk_emb(ext, src, a, b)
            item.append((f"s{si}", fe, se))
        refs[person] = item
        log(f"[ref] {person} 4 段就绪")
    people = sorted(refs)

    def mean_ref(person, kind):
        vv = [e for _, f, s in refs[person] for e in [(f if kind == 'face' else s)] if e is not None]
        if not vv:
            return None
        v = np.mean(vv, axis=0)
        return v / (np.linalg.norm(v) + 1e-9)

    F = {p: mean_ref(p, 'face') for p in people}
    S = {p: mean_ref(p, 'spk') for p in people}

    # ---------- 同人正例 / 跨人负例 ----------
    pos_f, neg_f, pos_s, neg_s = [], [], [], []
    for p in people:
        fs = [f for _, f, _ in refs[p] if f is not None]
        ss = [s for _, _, s in refs[p] if s is not None]
        for i in range(len(fs)):
            for j in range(i + 1, len(fs)):
                pos_f.append(cos_dist(fs[i], fs[j]))
        for i in range(len(ss)):
            for j in range(i + 1, len(ss)):
                pos_s.append(cos_dist(ss[i], ss[j]))
    for i, a in enumerate(people):
        for b in people[i + 1:]:
            neg_f.append(cos_dist(F[a], F[b]))
            neg_s.append(cos_dist(S[a], S[b]))

    def stats(v, tag):
        v = [x for x in v if x is not None]
        if not v:
            return {}
        return {"tag": tag, "n": len(v), "min": round(min(v), 4), "p05": round(float(np.percentile(v, 5)), 4),
                "median": round(float(np.median(v)), 4), "p95": round(float(np.percentile(v, 95)), 4),
                "max": round(max(v), 4)}

    summary = {
        "face_same_person_pairs": stats(pos_f, "同人不同段（正例）"),
        "face_cross_person": stats(neg_f, "跨人（负例）"),
        "spk_same_person_pairs": stats(pos_s, "同人不同段（正例）"),
        "spk_cross_person": stats(neg_s, "跨人（负例）"),
        "models": {"face": f"w600k_r50.onnx (ArcFace R50, 512d, cosine)",
                   "speaker": "campplus_cn_en_common_200k.onnx (3D-Speaker CAM++ 192d, kaldi 80d fbank+CMN, cosine)"},
        "refs": {p: {"face": None if F[p] is None else "ok", "spk": None if S[p] is None else "ok"} for p in people},
    }
    for k in ("face_same_person_pairs", "face_cross_person", "spk_same_person_pairs", "spk_cross_person"):
        if summary[k]:
            log(f"{k:28s} {summary[k]}")
    if args.selftest:
        Path(args.json).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        log(f"自检摘要 → {args.json}")
        return 0

    # ---------- 70 条 identity_mismatch ----------
    files = sorted(F_DIR.glob("*.mp4"))
    pat = re.compile(r"F_(p\d{2})_on_(p\d{2})_voice(p\d{2})_seg(\d)")
    rows = []
    for n, mp4 in enumerate(files, 1):
        m = pat.search(mp4.name)
        if not m:
            log(f"[skip] 解析不了文件名 {mp4.name}")
            continue
        fsrc, body, vsrc, seg = m.groups()
        fe = clip_face_emb(sess, det, mp4, n=6)
        # 这些 F 片段是"按段切好的产物"，时间轴从 0 开始，不能套 L0 的段偏移
        # （套了会越界 → 采不到 1s → embedding 为 None，70 条里只有 24 条算得出来）。
        # 片段长短不一（7.9s ~ 136s），统一用整条音轨；换声是全片生效的。
        se = clip_spk_emb(ext, mp4)
        row = {
            "file": mp4.name, "face_source": fsrc, "person": body, "voice_source": vsrc,
            "segment": f"s{seg}",
            "d_face_to_face_source": cos_dist(fe, F.get(fsrc)),
            "d_face_to_person": cos_dist(fe, F.get(body)),
            "d_spk_to_voice_source": cos_dist(se, S.get(vsrc)),
            "d_spk_to_person": cos_dist(se, S.get(body)),
        }
        rows.append(row)
        if n % 10 == 0:
            log(f"[{n}/{len(files)}] {mp4.name}")

    if rows:
        with open(args.out, "w", encoding="utf-8-sig", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
            w.writeheader()
            for r in rows:
                w.writerow({k: (round(v, 4) if isinstance(v, float) else v) for k, v in r.items()})

        def agg(key):
            v = [r[key] for r in rows if isinstance(r[key], float)]
            return {"n": len(v), "median": round(float(np.median(v)), 4)} if v else {}

        # 判定：脸更像 face_source 而不是 person；声更像 voice_source 而不是 person
        face_ok = sum(1 for r in rows if isinstance(r["d_face_to_face_source"], float)
                      and isinstance(r["d_face_to_person"], float)
                      and r["d_face_to_face_source"] < r["d_face_to_person"])
        spk_ok = sum(1 for r in rows if isinstance(r["d_spk_to_voice_source"], float)
                     and isinstance(r["d_spk_to_person"], float)
                     and r["d_spk_to_voice_source"] < r["d_spk_to_person"])
        summary["identity_mismatch"] = {
            "n": len(rows),
            "d_face_to_face_source": agg("d_face_to_face_source"),
            "d_face_to_person": agg("d_face_to_person"),
            "d_spk_to_voice_source": agg("d_spk_to_voice_source"),
            "d_spk_to_person": agg("d_spk_to_person"),
            "face_matches_face_source": f"{face_ok}/{len(rows)}",
            "voice_matches_voice_source": f"{spk_ok}/{len(rows)}",
        }
        log(f"脸更像 face_source: {face_ok}/{len(rows)}；声更像 voice_source: {spk_ok}/{len(rows)}")
        log(f"CSV → {args.out}")

    Path(args.json).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"摘要 → {args.json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
