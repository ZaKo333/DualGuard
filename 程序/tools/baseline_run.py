"""基线批跑：把样本跑成 `p_fake_raw` / `p_fake_pipe` 两列，并给出 EER / BPCER。

口径与前一套实现一致，照抄不解释：

- `p_fake_raw`：模型原生输出。**绕过尺寸分层、VoteGate、EMA、hit**，
  拿了就写，代表"模型自己怎么看"。
- `p_fake_pipe`：完整流水线输出。人脸走 `_SIZE_BANDS` 分层 + 退化降权，
  再经 VoteGate 去重、Fuser 时序后处理；音频同理只经 VoteGate 去重。

两者相减就是"我们的工程处理拿走了什么/补回了什么"。这个差值必须能被单独看见，
所以这里绝不允许 `pipe` 反过来影响 `raw` 的计算路径。

**输入口径与线上一致**：视频按帧裁「人脸 +22% 边距」的原生分辨率小块，
短边不足 160px 时放大到 160（服务端 `_recheck_frame` 就是这么做的），
不再把整帧缩到 384 宽——那个口径测出来的 Δ 主要来自缩放损失，
同一张 AI 图原生 0.77、缩到脸 110px 只剩 0.23，与线上不是一回事。

指标口径：
- 样本级聚合：一条视频取整段 max（与 cascade 的批内 max 一致），音频取窗口 max；
- EER、BPCER@FPR=1%、AUC 按 kind 分别算，需要同时有真/假样本才输出；
- 命名要符合 `L{档位}-{real|fake}-{工具}-{编号}_{场景}`，否则不进指标（只进明细）。

用法：

    set SHENYING_RECHECK_KEY=<你的 X-API-Key>
    python tools\\baseline_run.py --dir 鉴真基线测试\\视频 --allow-suffix
    python tools\\baseline_run.py --stub --dir out\\tmp_baseline --allow-suffix   # 无服务端自测
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server.core.degradation import _SIZE_BANDS, estimate  # noqa: E402
from server.core.fusion import FusionConfig, Fuser, VoteGate  # noqa: E402

SMALL_FACE_PX = 90          # 与 server/core/session.py 的 SMALL_FACE_PX 保持一致
TROPA_WINDOW_S = 4.04       # tropa 写死的输入长度，切窗必须按它来
AUDIO_SR = 16000


# ---------------------------------------------------------------------------- 样本读取


def sniff_kind(path: Path) -> str:
    """靠魔数判类：JPEG/PNG → image，MP4(ftyp) → video，其余按音频试。

    mp4 的判据是 `[4:8] == b"ftyp"`——ISO BMFF 把品牌放在第 4 字节，
    而 mp4/mov/m4a 都走这个头，所以视频和音频容器在这一步区分不了，
    真正的区分交给扩展名（.wav/.mp4）或调用方显式指定。
    """
    head = path.read_bytes()[:12]
    if head[:2] == b"\xff\xd8" or head[:8] == b"\x89PNG\r\n\x1a\n":
        return "image"
    if head[4:8] == b"ftyp" and path.suffix.lower() in {".mp4", ".mov", ".m4v", ".webm"}:
        return "video"
    return "audio"


def load_image(path: Path) -> np.ndarray:
    import cv2

    buf = np.frombuffer(path.read_bytes(), np.uint8)
    img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("不是可解码的图片")
    return img


def load_audio(path: Path) -> np.ndarray:
    """任意容器 → 16k 单声道 float32，幅度 [-1, 1]。

    优先用 av（能解 mp4/aac/opus）；没装 av 时退回标准库 wave 读裸 WAV，
    这样在没有解码器的机器上至少能跑 WAV 样本，不会整批报错。
    """
    try:
        return _load_audio_av(path)
    except ImportError:
        return _load_audio_wave(path)


def _load_audio_av(path: Path) -> np.ndarray:
    import av

    with av.open(str(path)) as box:
        stream = next((s for s in box.streams if s.type == "audio"), None)
        if stream is None:
            raise ValueError("文件里没有音频轨")
        resampler = av.audio.resampler.AudioResampler(format="s16", layout="mono", rate=AUDIO_SR)
        chunks: list[np.ndarray] = []
        for frame in box.decode(stream):
            for out in resampler.resample(frame):
                chunks.append(out.to_ndarray().reshape(-1))
        for out in resampler.resample(None):
            chunks.append(out.to_ndarray().reshape(-1))
    if not chunks:
        raise ValueError("解码后没有样本")
    pcm = np.concatenate(chunks).astype(np.int16)
    return (pcm.astype(np.float32) / 32768.0).clip(-1.0, 1.0)


def _load_audio_wave(path: Path) -> np.ndarray:
    import wave

    with wave.open(str(path), "rb") as w:
        if w.getsampwidth() != 2:
            raise ValueError("退回 wave 解码时只支持 16bit PCM")
        sr, ch = w.getframerate(), w.getnchannels()
        raw = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768.0
    if ch > 1:
        raw = raw.reshape(-1, ch).mean(axis=1)
    if sr != AUDIO_SR and raw.size:
        # 简单线性重采样：基线只看模型输出，不需要高保真
        n = int(round(raw.size * AUDIO_SR / sr))
        raw = np.interp(np.linspace(0, raw.size - 1, n), np.arange(raw.size), raw).astype(np.float32)
    return raw.clip(-1.0, 1.0)


# ---------------------------------------------------------------------------- 后端


class StubBackend:
    """确定性假模型：同样的输入永远给同样的分。只为把链路跑通，不代表任何精度。"""

    name = "stub"

    def image(self, bgr: np.ndarray) -> float:
        h, w = bgr.shape[:2]
        # 用一个跟内容相关、但幅度落在 [0.05, 0.95] 的量当"模型输出"
        return round(float((int(bgr[::7, ::7].mean() * 37) % 900) / 1000.0 + 0.05), 4)

    def audio(self, pcm: np.ndarray) -> float:
        rms = float(np.sqrt(np.mean(np.square(pcm)))) if pcm.size else 0.0
        return round(min(0.95, rms * 40.0), 4)


class GenDBackend:
    """真实后端：直接把图交给人脸复核模型（GenD），不做任何后处理。"""

    name = "gend"

    def __init__(self, url: str, key: str, timeout_s: float = 30.0) -> None:
        from server.core.recheck import RemoteRecheck

        self._re = RemoteRecheck(url, key=key, endpoint="/api/v1/detect/cascade", timeout_s=timeout_s)

    def image(self, bgr: np.ndarray) -> float | None:
        import cv2

        ok, enc = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
        if not ok:
            self.last_note = "JPEG 编码失败"
            return None
        out = self._re.analyze([enc.tobytes()], {"source": "baseline"})
        if out is None or out.p_fake is None:
            # 上游的拒绝理由写在 outcome.note 里（如 code=2102 未检测到人脸）。
            # 光记"模型无输出"，采完 60 段才发现全是 2102 就晚了。
            self.last_note = (getattr(out, "note", "") or "无输出").strip()
            return None
        self.last_note = ""
        return out.p_fake

    def audio(self, pcm: np.ndarray) -> float | None:
        raise NotImplementedError("音频请用 TropaBackend")


class TropaBackend:
    name = "tropa"

    def __init__(self, url: str, key: str, timeout_s: float = 60.0) -> None:
        from server.core.audio_recheck import RemoteAudioRecheck, wav_bytes

        self._re = RemoteAudioRecheck(url, key=key, endpoint="/api/v1/detect/voice", timeout_s=timeout_s)
        self._wav = wav_bytes

    def audio(self, pcm: np.ndarray) -> float | None:
        pcm16 = (pcm * 32767.0).astype(np.int16)
        out = self._re.analyze(pcm16, AUDIO_SR)
        return None if out is None else out.p_fake


# ---------------------------------------------------------------------------- 行


@dataclass
class Row:
    sample: str
    kind: str
    round_id: int = 0
    face_px: int = 0
    band: str = ""
    edge_density: float | None = None
    grade: int = -1
    voted: bool = False
    p_fake_raw: float | None = None
    p_fake_pipe: float | None = None
    note: str = ""

    def as_dict(self) -> dict:
        return {
            "sample": self.sample,
            "kind": self.kind,
            "round_id": self.round_id,
            "face_px": self.face_px,
            "band": self.band,
            "edge_density": "" if self.edge_density is None else round(float(self.edge_density), 4),
            "grade": self.grade,
            "voted": int(self.voted),
            # csv 里的 nan 直接用空串写，Excel/ pandas 都读得出"缺失"，也比字符串 nan 老实
            "p_fake_raw": "" if self.p_fake_raw is None else round(float(self.p_fake_raw), 6),
            "p_fake_pipe": "" if self.p_fake_pipe is None else round(float(self.p_fake_pipe), 6),
            "note": self.note,
        }


def band_of(face_px: int) -> str:
    for limit, t_clear, _t_mild in _SIZE_BANDS:
        if limit is None or face_px < limit:
            return f"<{limit}px clear>{t_clear:.4f}"
    return "?"


def _fmt(p: float | None) -> str:
    if p is None:
        return "nan"
    return "nan" if (isinstance(p, float) and math.isnan(p)) else f"{p:.4f}"


# ---------------------------------------------------------------------------- 图片


def run_image(path: Path, backend, gate: VoteGate, fuser: Fuser) -> list[Row]:
    from client.facedet import FaceDet

    bgr = load_image(path)
    det = FaceDet()
    faces = det.detect(bgr)
    if not faces:
        return [Row(path.name, "image", p_fake_raw=None, note="未检测到人脸")]

    x, y, w, h = max(faces, key=lambda f: f[2] * f[3])[:4]
    face_px = int(min(w, h))
    crop = bgr[max(0, y): y + h, max(0, x): x + w]
    row = Row(path.name, "image", round_id=1, face_px=face_px, band=band_of(face_px))

    raw = backend.image(crop)
    row.p_fake_raw = raw
    if raw is None:
        row.note = "模型无输出"
        return [row]

    if face_px < SMALL_FACE_PX:
        # 分辨率不足与磨皮在频域里同形，这里不猜：只报 raw，pipe 留空
        row.grade = -1
        row.note = "unevaluated（人脸过小，无法分层）"
        return [row]

    est = estimate(crop, face_px)
    row.edge_density = est.get("edge_density")
    row.grade = int(est.get("grade", -1))
    shrunk = 0.5 + (float(raw) - 0.5) * float(est.get("factor", 1.0))

    # 单个样本 = 一轮复核；窗口设 0 让它立刻出票，避免批量跑时白等
    row.voted = gate.offer("face", 1, shrunk, now=0.0, quality=est)
    if row.voted:
        payload = gate.take()
        if payload:
            fused, _alert = fuser.update(payload["face"], payload["audio"], now=0.0,
                                         quality=payload.get("quality"))
            row.p_fake_pipe = fused.get("ema", shrunk)
            row.note = f"fused {fused.get('state')}"
    if row.p_fake_pipe is None:
        row.p_fake_pipe = shrunk
        row.note = row.note or "未投票，取降权后值"
    return [row]


# ---------------------------------------------------------------------------- 视频
#
# 生产链路是「客户端只传人脸（脸 +22% 边距，原生分辨率）→ 服务端每轮攒 8 帧送 GenD」。
# 所以 baseline 的 pipe 列必须复现同一个输入口径：**按帧裁人脸，不缩放**。
# 早期版本把整帧缩到 384 宽再送，测出来的 Δ 主要由缩放损失主导，
# 与线上完全不是一回事（同一张 AI 图原生 0.77，缩到脸 110px 只剩 0.23）。

FACE_MARGIN = 0.22          # 与 client/capture.py 的 face_patch 边距一致
MAX_FRAMES_PER_CLIP = 8     # 与 recheck.window_frames 默认值一致


def sample_frames(path: Path, fps: float, limit: int) -> list[tuple[int, np.ndarray, float]]:
    """按时间间隔抽帧，返回 [(帧号, BGR, 时间秒)]。"""
    import cv2

    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        raise ValueError("打不开视频")
    src_fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    step = max(int(round(src_fps / max(fps, 0.1))), 1)
    out: list[tuple[int, np.ndarray, float]] = []
    idx = 0
    while len(out) < limit:
        ok, frame = cap.read()
        if not ok:
            break
        if idx % step == 0:
            out.append((idx, frame, idx / src_fps))
        idx += 1
    cap.release()
    return out


def crop_face_patch(bgr: np.ndarray, det, margin: float = FACE_MARGIN, min_side: int = 160):
    """裁出「人脸 + margin 边距」的原生分辨率图块，与客户端上传口径一致。

    短边不足 `min_side` 时按倍数放大（INTER_CUBIC）——这是**复现服务端**
    而不是美化数据：`server/core/session.py::_recheck_frame` 在发往 GenD 前
    就把人脸放大到短边 ≥160，否则上游直接回 `code=2102 未检测到人脸`
    （实测 65px 的补丁一个都过不去）。
    """
    import cv2

    faces = det.detect(bgr)
    if not faces:
        return None, 0
    x, y, w, h = max(faces, key=lambda f: f[2] * f[3])[:4]
    pad = int(round(max(w, h) * margin))
    H, W = bgr.shape[:2]
    x0, y0 = max(0, x - pad), max(0, y - pad)
    x1, y1 = min(W, x + w + pad), min(H, y + h + pad)
    patch = bgr[y0:y1, x0:x1]
    if patch.size == 0:
        return None, 0
    face_px = int(min(w, h))
    if face_px < min_side:
        scale = min_side / max(face_px, 1)
        patch = cv2.resize(patch, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    return patch, face_px


def run_video(path: Path, backend, fps: float = 4.0, limit: int = MAX_FRAMES_PER_CLIP) -> list[Row]:
    from client.facedet import FaceDet

    det = FaceDet()
    rows: list[Row] = []
    frames = sample_frames(path, fps, limit)
    if not frames:
        return [Row(path.name, "video", p_fake_raw=None, note="抽不到帧")]

    raws: list[float] = []
    worst_grade = -1
    grades: list[int] = []
    face_px_last = 0
    for n, (_idx, bgr, _t) in enumerate(frames, start=1):
        patch, face_px = crop_face_patch(bgr, det)
        row = Row(path.name, "video", round_id=n, face_px=face_px, band=band_of(face_px) if face_px else "")
        face_px_last = face_px or face_px_last
        if patch is None:
            row.note = "本帧未检出人脸"
            rows.append(row)
            continue
        raw = backend.image(patch)
        row.p_fake_raw = raw
        if raw is None:
            row.note = f"模型无输出：{getattr(backend, 'last_note', '')}".strip("：")
            rows.append(row)
            continue
        raws.append(float(raw))
        if face_px >= SMALL_FACE_PX:
            est = estimate(patch, face_px)
            g = int(est.get("grade", -1))
            grades.append(g)
            worst_grade = max(worst_grade, g)
            row.edge_density = est.get("edge_density")
            row.grade = g
        else:
            row.grade = -1
            row.note = "unevaluated（人脸过小，不分层）"
        rows.append(row)

    # 一轮 = 一条视频：模型侧本来就是批内取 max，pipe 侧按最差档位打折
    if raws:
        round_raw = max(raws)
        # 折扣系数必须跟线上同源：这里曾硬编码 0.5，线上 GRADE_FACTOR[2] 后来调到 0.60，
        # 结果跑分报告的 pipe 分比真机低一截，两边对不上。现在直接取线上常量。
        from server.core.degradation import GRADE_FACTOR
        factor = GRADE_FACTOR.get(worst_grade, 1.0) if worst_grade >= 0 else 1.0
        round_pipe = 0.5 + (round_raw - 0.5) * factor
        rows.append(
            Row(
                path.name, "video", round_id=0, face_px=face_px_last,
                band=band_of(face_px_last) if face_px_last else "",
                grade=worst_grade, voted=True,
                p_fake_raw=round(round_raw, 6), p_fake_pipe=round(round_pipe, 6),
                note=f"整段汇总（{len(raws)}/{len(frames)} 帧有分，档位 {worst_grade}，factor {factor}）",
            )
        )
    return rows


# ---------------------------------------------------------------------------- 音频


def run_audio(path: Path, backend, gate: VoteGate, fuser: Fuser) -> list[Row]:
    pcm = load_audio(path)
    win = int(TROPA_WINDOW_S * AUDIO_SR)
    rows: list[Row] = []
    for idx in range(0, max(len(pcm) - win + 1, 0), win):
        chunk = pcm[idx: idx + win]
        if chunk.size < win // 2:
            break
        rid = idx // win + 1
        row = Row(path.name, "audio", round_id=rid, note=f"窗口 {idx / AUDIO_SR:.2f}s 起")
        raw = backend.audio(chunk)
        row.p_fake_raw = raw
        if raw is None:
            row.note += " · 模型无输出"
            rows.append(row)
            continue
        # 音频没有退化分层，pipe 只体现"轮次去重 + 时序后处理"
        row.voted = gate.offer("audio", rid, float(raw), now=float(rid))
        if row.voted:
            payload = gate.take()
            if payload:
                fused, _alert = fuser.update(payload["face"], payload["audio"], now=float(rid))
                row.p_fake_pipe = fused.get("ema", raw)
        row.p_fake_pipe = raw if row.p_fake_pipe is None else row.p_fake_pipe
        rows.append(row)
    if not rows:
        rows.append(Row(path.name, "audio", p_fake_raw=None, note="样本短于一个 tropa 窗口"))
    return rows


# ---------------------------------------------------------------------------- 指标
#
# 口径：四组（V-real/V-fake/A-real/A-fake）各画 DET，取 FPR=1% 的门限。
# 这里实现两条最容易解释的：
#   - EER：FPR 与 FNR 相等的那个点，越低越好（0.5 = 瞎猜）
#   - BPCER@FPR=1%：误拒率，在"只允许 1% 真人被误判"的前提下，还有多少假货漏过去
# AUC 顺手给一个，它跟阈值无关，能看出模型的排序能力有没有被管线破坏。
#
# 样本级聚合按"一条视频一个分"取 max（与 cascade 的 _aggregate 一致）；
# 帧级行不参与指标，否则长度不同的视频权重不一样。

LABEL_RE = __import__("re").compile(r"^L(\d)-(real|fake)-([^-]*)-(\d+)")


def parse_label(name: str) -> dict:
    m = LABEL_RE.match(name)
    if not m:
        return {"labelled": False}
    return {
        "labelled": True,
        "level": int(m.group(1)),
        "is_fake": m.group(2) == "fake",
        "tool": m.group(3) or "none",
        "idx": m.group(4),
    }


def sample_scores(rows: list[Row], kind: str, col: str) -> dict[str, float]:
    """按样本聚合：同一样本取该列最大值（视频用整段汇总行，音频取窗口 max）。"""
    out: dict[str, float] = {}
    for r in rows:
        if r.kind != kind or not r.sample.endswith(_suffix_of(r.sample)):
            pass
        if r.kind != kind:
            continue
        v = getattr(r, col)
        if v is None:
            continue
        if r.kind == "video" and r.round_id != 0:
            continue      # 视频只用整段汇总行，避免帧数多的样本被加权
        key = r.sample
        out[key] = max(out.get(key, 0.0), float(v))
    return out


def _suffix_of(_name: str) -> str:  # 占位，保持 sample_scores 可读性；真实过滤在 kind 上
    return ""


def roc_curve(pos: list[float], neg: list[float], steps: int = 1000):
    """返回 [(阈值, FPR, TPR)]，阈值从高到低扫。"""
    pos_a, neg_a = np.asarray(pos, float), np.asarray(neg, float)
    if pos_a.size == 0 or neg_a.size == 0:
        return []
    out = []
    for i in range(steps + 1):
        t = 1.0 - i / steps
        fpr = float(np.mean(neg_a >= t))
        tpr = float(np.mean(pos_a >= t))
        out.append((t, fpr, tpr))
    return out


def eer_of(pos: list[float], neg: list[float]) -> float | None:
    curve = roc_curve(pos, neg)
    if not curve:
        return None
    best = min(curve, key=lambda c: abs(c[1] - (1.0 - c[2])))
    return round((best[1] + (1.0 - best[2])) / 2.0, 4)


def bpcer_at_fpr(pos: list[float], neg: list[float], max_fpr: float = 0.01) -> tuple[float | None, float | None]:
    """在 FPR ≤ max_fpr 的约束下取**检出最多**的那个工作点。

    这里取的是"约束内 TPR 最大"，不是"阈值最高"：阈值 1.0 永远满足 FPR=0，
    但它把所有样本都判成真，BPCER 直接变 1.0——第一版就这么写错了，
    自测里那条 "假全被抓住 → 0" 当场把它抓出来。并列时取 FPR 更大的那个，
    也就是把误报预算用满的操作点（标准做法）。
    """
    curve = roc_curve(pos, neg)
    ok = [c for c in curve if c[1] <= max_fpr]
    if not ok:
        return None, None
    t, fpr, tpr = max(ok, key=lambda c: (c[2], c[1]))
    return round(1.0 - tpr, 4), round(t, 4)


def auc_of(pos: list[float], neg: list[float]) -> float | None:
    if not pos or not neg:
        return None
    p, n = np.asarray(pos, float), np.asarray(neg, float)
    # Mann-Whitney U，处理并列用平均秩
    allv = np.concatenate([p, n])
    order = allv.argsort()
    ranks = np.empty_like(order, dtype=float)
    ranks[order] = np.arange(1, len(allv) + 1)
    # 并列秩平均
    uniq, inv, cnt = np.unique(allv, return_inverse=True, return_counts=True)
    sums = np.zeros(len(uniq))
    np.add.at(sums, inv, ranks)
    ranks = (sums / cnt)[inv]
    r_pos = ranks[: len(p)].sum()
    u = r_pos - len(p) * (len(p) + 1) / 2.0
    return round(float(u / (len(p) * len(n))), 4)


def metrics_table(rows: list[Row]) -> list[dict]:
    """按 kind 分别出指标：需要同时有真样本与假样本才有意义。"""
    out: list[dict] = []
    for kind, col in (("video", "p_fake_pipe"), ("video", "p_fake_raw"), ("audio", "p_fake_pipe"), ("audio", "p_fake_raw")):
        scores = sample_scores(rows, kind, col)
        pos, neg = [], []
        for name, s in scores.items():
            lab = parse_label(name)
            if not lab.get("labelled"):
                continue
            (pos if lab["is_fake"] else neg).append(s)
        if not pos or not neg:
            continue
        bpcer, thr = bpcer_at_fpr(pos, neg)
        out.append(
            {
                "kind": kind,
                "column": col,
                "n_fake": len(pos),
                "n_real": len(neg),
                "auc": auc_of(pos, neg),
                "eer": eer_of(pos, neg),
                "bpcer@fpr1%": bpcer,
                "thr@fpr1%": thr,
                "fake_median": round(float(np.median(pos)), 4),
                "real_median": round(float(np.median(neg)), 4),
            }
        )
    return out


# ---------------------------------------------------------------------------- 汇总


def summarize(rows: list[Row]) -> str:
    def med(key: str, kind: str | None = None) -> str:
        vals = [getattr(r, key) for r in rows
                if getattr(r, key) is not None and (kind is None or r.kind == kind)]
        return "nan" if not vals else f"{float(np.median(vals)):.4f}"

    lines = [
        f"样本 {len({r.sample for r in rows})} 个，行 {len(rows)} 条",
        f"  图片 raw 中位 {med('p_fake_raw', 'image')} / pipe 中位 {med('p_fake_pipe', 'image')}",
        f"  音频 raw 中位 {med('p_fake_raw', 'audio')} / pipe 中位 {med('p_fake_pipe', 'audio')}",
        f"  未评估 {sum(1 for r in rows if 'unevaluated' in r.note)} 条，"
        f"投票 {sum(1 for r in rows if r.voted)} 条",
    ]
    for r in rows:
        lines.append(
            f"    {r.sample:38s} {r.kind:5s} r{r.round_id} "
            f"px={r.face_px:3d} band={r.band:22s} edge={_fmt(r.edge_density)} "
            f"g={r.grade:2d} voted={int(r.voted)} raw={_fmt(r.p_fake_raw)} "
            f"pipe={_fmt(r.p_fake_pipe)} {r.note}"
        )
    return "\n".join(lines)


# ---------------------------------------------------------------------------- CLI


def collect(paths: list[Path], directory: Path | None, suffix_filter: bool) -> list[Path]:
    """无扩展名才收：带 .mp4/.jpg 的是原始素材，不属于 baseline 的输入口径。"""
    out: list[Path] = []
    for p in paths:
        if p.is_dir():
            out.extend(collect([], p, suffix_filter))
        elif p.exists():
            out.append(p)
    if directory is not None and directory.is_dir():
        for p in sorted(directory.rglob("*")):
            if p.is_file():
                out.append(p)
    if suffix_filter:
        out = [p for p in out if not p.suffix]
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="基线批跑：raw vs pipe 两列对照")
    ap.add_argument("paths", nargs="*", type=Path)
    ap.add_argument("--dir", type=Path, default=None)
    ap.add_argument("--out", type=Path, default=ROOT / "out" / "baseline.csv")
    ap.add_argument("--allow-suffix", action="store_true", help="连带扩展名的文件也收（默认只收无扩展名）")
    ap.add_argument("--stub", action="store_true", help="用确定性假模型，不需要服务端")
    ap.add_argument("--gen-url", default="http://127.0.0.1:20091")
    ap.add_argument("--audio-url", default=None,
                    help="音频复核服务地址；人脸与音频分进程部署时用（默认与 --gen-url 同址）")
    ap.add_argument("--key", default="", help="X-API-Key（人脸与音频两套 upstream 共用）")
    ap.add_argument("--json-out", type=Path, default=None)
    ap.add_argument("--fps", type=float, default=4.0, help="视频抽帧率（默认 4fps，与生产复核节奏接近）")
    ap.add_argument("--frames", type=int, default=MAX_FRAMES_PER_CLIP, help="每条视频最多抽几帧")
    ap.add_argument("--no-audio", action="store_true", help="视频样本不连带跑同名 wav")
    ap.add_argument("--metrics-out", type=Path, default=ROOT / "out" / "baseline_metrics.csv")
    args = ap.parse_args()

    files = collect(args.paths, args.dir, suffix_filter=not args.allow_suffix)
    if not files:
        print("[FAIL] 没有找到样本（默认只收无扩展名文件，加 --allow-suffix 可放宽）")
        return 2

    if args.stub:
        img_backend, aud_backend = StubBackend(), StubBackend()
    else:
        img_backend = GenDBackend(args.gen_url, args.key)
        # 人脸与音频可能是两个进程（20091 GenD / 20092 tropa），音频不能跟着
        # 人脸地址走，否则会打到只加载了视觉模型的实例上。
        aud_backend = TropaBackend(args.audio_url or args.gen_url, args.key)

    rows: list[Row] = []
    for path in files:
        kind = sniff_kind(path)
        # 每个样本单独一套状态：不能让上一个样本的 EMA 污染这一个的 pipe
        gate = VoteGate(window_s=0.0)
        fuser = Fuser(FusionConfig())
        try:
            if kind == "image":
                rows.extend(run_image(path, img_backend, gate, fuser))
            elif kind == "video":
                rows.extend(run_video(path, img_backend, fps=args.fps, limit=args.frames))
                # 同名的 wav 一并跑音频（录制器就是这么产出的三件套）
                wav = path.with_suffix(".wav")
                if wav.exists() and not args.no_audio:
                    rows.extend(run_audio(wav, aud_backend, VoteGate(window_s=0.0), Fuser(FusionConfig())))
            else:
                rows.extend(run_audio(path, aud_backend, gate, fuser))
        except Exception as e:  # noqa: BLE001
            rows.append(Row(path.name, kind, p_fake_raw=None, note=f"异常 {type(e).__name__}: {e}"))

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].as_dict().keys()))
        writer.writeheader()
        for r in rows:
            writer.writerow(r.as_dict())
    if args.json_out:
        args.json_out.write_text(json.dumps([r.as_dict() for r in rows], ensure_ascii=False, indent=2),
                                 encoding="utf-8")

    print(summarize(rows))
    print(f"\n写出 {args.out}（{len(rows)} 行）")

    table = metrics_table(rows)
    if table:
        args.metrics_out.parent.mkdir(parents=True, exist_ok=True)
        with args.metrics_out.open("w", newline="", encoding="utf-8-sig") as fh:
            writer = csv.DictWriter(fh, fieldnames=list(table[0].keys()))
            writer.writeheader()
            for t in table:
                writer.writerow(t)
        print("\n== 指标（样本级，一条视频/一段音频算一个）==")
        head = ("kind", "column", "n假", "n真", "AUC", "EER", "BPCER@1%", "阈值", "假中位", "真中位")
        print("{:<7s}{:<17s}{:>5s}{:>5s}{:>8s}{:>8s}{:>10s}{:>8s}{:>8s}{:>8s}".format(*head))
        for t in table:
            def f(v, nd=3):
                return "n/a" if v is None else f"{v:.{nd}f}"
            print("{:<7s}{:<17s}{:>5d}{:>5d}{:>8s}{:>8s}{:>10s}{:>8s}{:>8s}{:>8s}".format(
                t["kind"], t["column"], t["n_fake"], t["n_real"],
                f(t["auc"]), f(t["eer"]), f(t["bpcer@fpr1%"]) if t["bpcer@fpr1%"] is not None else "n/a",
                f(t["thr@fpr1%"]) if t["thr@fpr1%"] is not None else "n/a",
                f(t["fake_median"]), f(t["real_median"]),
            ))
        print(f"写出 {args.metrics_out}")
    else:
        print("\n[跳过指标] 没有同时凑齐真样本与假样本（文件名要符合 L{n}-{real|fake}-{工具}-{编号}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
