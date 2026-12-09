#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""baseline_run.py —— 鉴真基线测试跑分器（独立实现）

用途
----
给「不同美颜/降噪档位」的样本跑分，输出**逐帧** CSV，用 raw / pipe 两列对照，
把「模型对美颜的敏感度」和「我们自己管线的损伤」分开。

    raw  = 原始解码帧 → 人脸框 ×1.12 外扩 → 原分辨率裁剪 → PNG（无损）
    pipe = 同一裁剪 → 缩到 384 宽（INTER_AREA）→ JPEG q75      ← 线上真实链路

两者之差就是"管线自伤"；跨档位之差才是"美颜/降噪伤害"。

为什么要有第二套
----------------
服务端已有一套 `素材与源码\\tools\\baseline_run.py`。**两套独立实现、同一口径**，
`Δ` 对不上就说明有一处口径理解错了 —— 这比任何单边数字都值钱。口径见
`设计与开发文档\\05-协作结论与待办.md`：
  * CSV 里视频名**不带扩展名**
  * **同一张 CSV 双列**（p_fake_raw / p_fake_pipe），不是两个目录
  * 缺值写**空串**，不写 0
  * 人脸短边 < 96px 只记 raw，pipe 留空（标 unevaluated）
  * 音频按 4.04s 切窗，每窗一行

用法
----
    # 单图冒烟
    python baseline_run.py --input 路径\\real_face.jpg

    # 一批视频（目录）
    python baseline_run.py --input "..\\视频\\L0" --fps 4

    # 对已有 CSV 出 Δ 汇总表
    python baseline_run.py --summarize

退出码：0 全部成功；1 有帧失败；2 参数/环境错误。
"""

from __future__ import annotations

import argparse
import base64
import csv
import json
import os
import re
import shutil
import statistics
import sys
import tempfile
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Iterator

import cv2
import numpy as np

# ---------------------------------------------------------------- 约定常量

CSV_COLUMNS = [
    "frame_idx", "timestamp_s",
    "p_fake_raw", "conf_raw", "p_fake_pipe", "conf_pipe",
    "bbox_x", "bbox_y", "bbox_w", "bbox_h",
    "lat_raw_ms", "lat_pipe_ms", "grade",
]

VIDEO_EXT = {".mp4", ".mkv", ".avi", ".mov", ".webm", ".flv", ".ts", ".m4v"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}
AUDIO_EXT = {".wav", ".flac", ".mp3", ".m4a", ".aac", ".opus", ".ogg"}

PIPE_WIDTH = 384          # 与 configs/client.yaml 的 capture.max_width 一致
PIPE_QUALITY = 75         # 与 capture.jpeg_quality 一致
EXPAND = 0.06             # 与 client/roi.py::_smooth() 的 pad 一致 → 边长 ×1.12
SMALL_FACE_PX = 96        # 与 server/core/degradation.py 一致
RAW_MAX_SIDE = 1200       # raw 变体的上限：再大 PNG 会超请求体，且线上 ROI 也不会更大
VOICE_WINDOW_S = 4.04     # 与 rh-ai-detector 的 voice 切窗一致

ROOT = Path(__file__).resolve().parents[2]
YU_NET = ROOT / "素材与源码" / "models" / "yunet.onnx"
SERVER_YAML = ROOT / "素材与源码" / "configs" / "server.yaml"
DEFAULT_OUT = ROOT / "鉴真基线测试" / "结果" / "raw"


# ---------------------------------------------------------------- 小工具

def log(msg: str) -> None:
    print(f"[baseline] {msg}", flush=True)


def die(msg: str, code: int = 2) -> None:
    print(f"[baseline][ERROR] {msg}", file=sys.stderr, flush=True)
    raise SystemExit(code)


def empty(v: Any) -> str:
    """CSV 里"没有值"一律空串。0 和 None 是两件事，别混。"""
    if v is None or v == "":
        return ""
    if isinstance(v, float):
        return f"{v:.4f}".rstrip("0").rstrip(".") or "0"
    return str(v)


def non_ascii(p: Path) -> bool:
    try:
        str(p).encode("ascii")
        return False
    except UnicodeEncodeError:
        return True


# ---------------------------------------------------------------- 人脸检测

class FaceFinder:
    """YuNet 检测器。中文路径会让 cv2.FaceDetectorYN_create 静默降级成 Haar，
    所以模型先复制到 ASCII 临时路径再加载（经典坑，这里兜底）。"""

    def __init__(self, model: Path = YU_NET) -> None:
        if not model.exists():
            die(f"找不到 YuNet 模型：{model}\n（素材与源码\\models\\yunet.onnx，232KB）")
        src = model
        if non_ascii(model):
            tmp = Path(tempfile.gettempdir()) / f"sv_yunet_{os.getpid()}.onnx"
            shutil.copyfile(model, tmp)
            src = tmp
            self._tmp = tmp
        else:
            self._tmp = None
        self.det = cv2.FaceDetectorYN_create(str(src), "", (320, 320), 0.7, 0.3, 1)
        self._size = (320, 320)

    def close(self) -> None:
        if self._tmp and self._tmp.exists():
            self._tmp.unlink(missing_ok=True)

    def box(self, img: np.ndarray) -> tuple[int, int, int, int] | None:
        h, w = img.shape[:2]
        if (w, h) != self._size:
            self.det.setInputSize((w, h))
            self._size = (w, h)
        _, faces = self.det.detect(img)
        if faces is None or len(faces) == 0:
            return None
        f = max(faces, key=lambda r: float(r[2]) * float(r[3]))
        x, y, fw, fh = (float(v) for v in f[:4])
        side = max(fw, fh) * (1 + 2 * EXPAND)
        cx, cy = x + fw / 2.0, y + fh / 2.0
        x0 = int(round(max(0, cx - side / 2)))
        y0 = int(round(max(0, cy - side / 2)))
        x1 = int(round(min(w, cx + side / 2)))
        y1 = int(round(min(h, cy + side / 2)))
        if x1 - x0 < 16 or y1 - y0 < 16:
            return None
        return x0, y0, x1 - x0, y1 - y0


# ---------------------------------------------------------------- 双路编码

def encode_raw(crop: np.ndarray) -> bytes:
    """原分辨率、无损（PNG）。太大才降级到 JPEG q95 —— 记进 meta。"""
    h, w = crop.shape[:2]
    if max(h, w) > RAW_MAX_SIDE:
        scale = RAW_MAX_SIDE / max(h, w)
        crop = cv2.resize(crop, (max(1, int(w * scale)), max(1, int(h * scale))),
                          interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".png", crop)
    if not ok:
        raise RuntimeError("PNG 编码失败")
    if buf.size > 4 * 1024 * 1024:
        ok, buf = cv2.imencode(".jpg", crop, [cv2.IMWRITE_JPEG_QUALITY, 95])
        if not ok:
            raise RuntimeError("JPEG 兜底编码失败")
    return buf.tobytes()


def encode_pipe(crop: np.ndarray) -> bytes:
    """线上链路：缩到 384 宽（INTER_AREA）→ JPEG q75。"""
    h, w = crop.shape[:2]
    if w > PIPE_WIDTH:
        scale = PIPE_WIDTH / w
        crop = cv2.resize(crop, (PIPE_WIDTH, max(1, int(round(h * scale)))),
                          interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", crop, [cv2.IMWRITE_JPEG_QUALITY, PIPE_QUALITY])
    if not ok:
        raise RuntimeError("JPEG 编码失败")
    return buf.tobytes()


# ---------------------------------------------------------------- 打分客户端

class Scorer:
    """直接打外部套件（10091）的 /api/v1/detect/light，**逐帧**取 p_fake。

    不用 /cascade：cascade 是"一批帧出一个结论"，拿不到逐帧分数，
    而基线测试要的正是逐帧 Δ。
    """

    def __init__(self, url: str, key: str, timeout: float = 30.0) -> None:
        self.url = url.rstrip("/")
        self.key = key
        self.timeout = timeout

    def _post(self, path: str, body: dict) -> dict:
        data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(
            f"{self.url}{path}", data=data, method="POST",
            headers={"Content-Type": "application/json", "X-API-Key": self.key},
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            return json.loads(r.read().decode("utf-8"))

    def light(self, jpg_or_png: bytes) -> tuple[float | None, float | None, str]:
        """返回 (p_fake, conf, note)。conf 恒 None —— light 接口不返回置信度，
        编一个出来就是假数据。"""
        body = {"frames": [base64.b64encode(jpg_or_png).decode("ascii")]}
        try:
            resp = self._post("/api/v1/detect/light", body)
        except urllib.error.HTTPError as e:
            return None, None, f"http {e.code}"
        except Exception as e:  # noqa: BLE001
            return None, None, f"{type(e).__name__}: {e}"
        if resp.get("code") != 0:
            return None, None, f"code={resp.get('code')} {resp.get('msg', '')}".strip()
        d = resp.get("data") or {}
        per = d.get("per_frame") or []
        p = per[0] if per else d.get("p_fake")
        if p is None:
            return None, None, "无分数"
        return float(p), None, ""

    def voice(self, audio_bytes: bytes) -> dict:
        body = {"audio": base64.b64encode(audio_bytes).decode("ascii")}
        try:
            return self._post("/api/v1/detect/voice", body)
        except urllib.error.HTTPError as e:
            return {"code": e.code, "msg": f"http {e.code}"}
        except Exception as e:  # noqa: BLE001
            return {"code": -1, "msg": f"{type(e).__name__}: {e}"}


# ---------------------------------------------------------------- 退化档位

class GradeProbe:
    """直接复用服务端的 degradation 估计，保证"档位"的定义只有一份。"""

    def __init__(self) -> None:
        self.fn = None
        try:
            sys.path.insert(0, str(ROOT / "素材与源码"))
            from server.core.degradation import estimate  # type: ignore
            self.fn = estimate
        except Exception as e:  # noqa: BLE001
            log(f"退化估计不可用（grade 列将留空）：{type(e).__name__}: {e}")

    def __call__(self, crop: np.ndarray) -> int | None:
        if self.fn is None:
            return None
        try:
            h, w = crop.shape[:2]
            q = self.fn(crop, min(h, w))
            return int(q.get("grade")) if q else None
        except Exception:  # noqa: BLE001
            return None


# ---------------------------------------------------------------- 输入枚举

def iter_inputs(paths: Iterable[str]) -> Iterator[Path]:
    for raw in paths:
        p = Path(raw)
        if p.is_dir():
            for f in sorted(p.rglob("*")):
                if f.suffix.lower() in (VIDEO_EXT | IMAGE_EXT | AUDIO_EXT):
                    yield f
        elif p.exists():
            yield p
        else:
            log(f"跳过不存在的路径：{p}")


def open_video(path: Path) -> tuple[cv2.VideoCapture, Path | None]:
    """中文路径会让 VideoCapture 静默打不开 —— 复制到 ASCII 临时路径兜底。"""
    cap = cv2.VideoCapture(str(path))
    if cap.isOpened():
        return cap, None
    cap.release()
    if not non_ascii(path):
        return cv2.VideoCapture(str(path)), None
    tmp = Path(tempfile.gettempdir()) / f"sv_vid_{os.getpid()}_{abs(hash(path.name)) % 9999}{path.suffix}"
    shutil.copyfile(path, tmp)
    log(f"中文路径兜底：{path.name} → 临时 ASCII 副本")
    return cv2.VideoCapture(str(tmp)), tmp


# ---------------------------------------------------------------- 单文件跑分

@dataclass
class RunStat:
    file: Path
    mode: str
    frames: int = 0
    rows: int = 0
    failed: int = 0
    csv_path: Path | None = None
    notes: list[str] = field(default_factory=list)


def run_image(path: Path, finder: FaceFinder, scorer: Scorer,
              probe: GradeProbe, out: Path, dry: bool) -> RunStat:
    stat = RunStat(file=path, mode="image")
    data = np.fromfile(str(path), dtype=np.uint8)  # 中文路径安全
    img = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if img is None:
        die(f"图片读不了：{path}")
    rows = _score_frame(img, 0, 0.0, finder, scorer, probe)
    if rows is None:
        stat.failed += 1
    else:
        stat.rows = 1
        if not dry:
            stat.csv_path = _write_csv(out, path, [rows])
    stat.frames = 1
    return stat


def run_video(path: Path, fps: float, finder: FaceFinder, scorer: Scorer,
              probe: GradeProbe, out: Path, dry: bool, workers: int,
              max_frames: int, stride: int = 1) -> RunStat:
    stat = RunStat(file=path, mode="video")
    cap, tmp = open_video(path)
    if not cap.isOpened():
        die(f"视频打不开：{path}")
    src_fps = cap.get(cv2.CAP_PROP_FPS) or 0.0
    if src_fps <= 1e-3:
        src_fps = 30.0
        stat.notes.append("源帧率读取失败，按 30fps 记时间戳")
    step = max(1, int(round(src_fps / max(fps, 0.01)))) if fps > 0 else 1

    jobs: list[tuple[int, float, np.ndarray]] = []
    idx = 0
    while len(jobs) < max_frames:
        ok, frame = cap.read()
        if not ok:
            break
        if idx % step == 0:
            jobs.append((len(jobs), idx / src_fps, frame))
        idx += 1
    cap.release()
    if tmp:
        tmp.unlink(missing_ok=True)

    stat.frames = len(jobs)
    if not jobs:
        die(f"没抽到帧（文件损坏或过短）：{path}")

    def work(job: tuple[int, float, np.ndarray]) -> dict | None:
        i, ts, frame = job
        return _score_frame(frame, i, ts, finder, scorer, probe)

    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        rows = list(ex.map(work, jobs))
    log(f"{path.name}: {len(jobs)} 帧 / {time.perf_counter() - t0:.1f}s")

    good = [r for r in rows if r is not None]
    stat.rows = len(good)
    stat.failed = len(rows) - len(good)
    if not dry and good:
        stat.csv_path = _write_csv(out, path, good)
    return stat


def _score_frame(img: np.ndarray, i: int, ts: float, finder: FaceFinder,
                 scorer: Scorer, probe: GradeProbe) -> dict | None:
    box = finder.box(img)
    if box is None:
        # 没有人脸不是"失败"，是一条"没证据"的行：p_fake 留空
        return {
            "frame_idx": i, "timestamp_s": round(ts, 3),
            "p_fake_raw": "", "conf_raw": "", "p_fake_pipe": "", "conf_pipe": "",
            "bbox_x": "", "bbox_y": "", "bbox_w": "", "bbox_h": "",
            "lat_raw_ms": "", "lat_pipe_ms": "", "grade": "",
        }
    x, y, w, h = box
    crop = img[y:y + h, x:x + w]
    face_px = min(h, w)

    t0 = time.perf_counter()
    p_raw, c_raw, note_raw = scorer.light(encode_raw(crop))
    lat_raw = (time.perf_counter() - t0) * 1000.0

    p_pipe = c_pipe = None
    lat_pipe: float | None = None
    if face_px >= SMALL_FACE_PX:
        t1 = time.perf_counter()
        p_pipe, c_pipe, note_pipe = scorer.light(encode_pipe(crop))
        lat_pipe = (time.perf_counter() - t1) * 1000.0
        if note_pipe and not note_raw:
            pass
    row = {
        "frame_idx": i,
        "timestamp_s": round(ts, 3),
        "p_fake_raw": empty(p_raw),
        "conf_raw": empty(c_raw),
        "p_fake_pipe": empty(p_pipe),
        "conf_pipe": empty(c_pipe),
        "bbox_x": x, "bbox_y": y, "bbox_w": w, "bbox_h": h,
        "lat_raw_ms": round(lat_raw, 1),
        "lat_pipe_ms": "" if lat_pipe is None else round(lat_pipe, 1),
        "grade": empty(probe(crop)),
    }
    if note_raw:
        row["_note"] = note_raw  # 只进 stderr 汇总，不进 CSV
    return row


def run_audio(path: Path, scorer: Scorer, out: Path, dry: bool) -> RunStat:
    stat = RunStat(file=path, mode="audio")
    data = path.read_bytes()
    if len(data) > 16 * 1024 * 1024:
        stat.notes.append("音频超过 16MB，被上游拒绝；请先裁剪")
        stat.failed += 1
        return stat
    resp = scorer.voice(data)
    if resp.get("code") != 0:
        stat.notes.append(f"voice 失败：{resp.get('code')} {resp.get('msg', '')}")
        stat.failed += 1
        return stat
    d = resp.get("data") or {}
    per = ((d.get("stages") or {}).get("voice_light") or {}).get("per_window") or []
    starts = (d.get("audio") or {}).get("window_starts_s") or [i * VOICE_WINDOW_S for i in range(len(per))]
    rows = []
    for i, p in enumerate(per):
        rows.append({
            "frame_idx": i, "timestamp_s": round(float(starts[i]), 3),
            "p_fake_raw": empty(float(p)), "conf_raw": "",
            "p_fake_pipe": "", "conf_pipe": "",
            "bbox_x": "", "bbox_y": "", "bbox_w": "", "bbox_h": "",
            "lat_raw_ms": "", "lat_pipe_ms": "", "grade": "",
        })
    stat.rows = len(rows)
    if rows and not dry:
        stat.csv_path = _write_csv(out, path, rows)
    return stat


def _write_csv(out_dir: Path, src: Path, rows: list[dict]) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"{src.stem}.csv"          # 口径：不带扩展名
    with target.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CSV_COLUMNS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)
    return target


# ---------------------------------------------------------------- Δ 汇总

LEVEL_RE = re.compile(r"^L(\d+)[-_](real|fake)", re.IGNORECASE)


def summarize(raw_dir: Path, out_dir: Path) -> int:
    groups: dict[tuple[str, int], list[float]] = {}
    files = 0
    for csv_path in sorted(raw_dir.glob("*.csv")):
        m = LEVEL_RE.match(csv_path.stem)
        if not m:
            log(f"跳过（文件名无 L{档}-real|fake 前缀）：{csv_path.name}")
            continue
        files += 1
        level, kind = int(m.group(1)), m.group(2).lower()
        with csv_path.open(newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                for col in ("p_fake_raw", "p_fake_pipe"):
                    v = (row.get(col) or "").strip()
                    if v:
                        try:
                            groups.setdefault((kind, level), []).append(float(v))
                        except ValueError:
                            pass
    if not groups:
        log("没有可汇总的数据")
        return 1

    med = {k: statistics.median(v) for k, v in groups.items()}
    base_real = med.get(("real", 0))
    base_fake = med.get(("fake", 0))
    lines = [
        "# 基线 Δ 汇总（按档位漂移）",
        "",
        f"来源：`{raw_dir}` · {files} 个 CSV · 中位数口径（帧级）",
        "",
        "| 类型 | 档位 | 样本数 | 中位 p_fake | Δ（相对 L0） | 判读 |",
        "|---|---|---|---|---|---|",
    ]
    for (kind, level) in sorted(med, key=lambda k: (k[0], k[1])):
        base = base_real if kind == "real" else base_fake
        d = None if base is None else med[(kind, level)] - base
        if d is None:
            verdict = "无 L0 基线"
        elif abs(d) < 0.10:
            verdict = "可接受"
        elif abs(d) < 0.20:
            verdict = "需降权"
        else:
            verdict = "必须提示用户"
        lines.append(
            f"| {kind} | L{level} | {len(groups[(kind, level)])} | "
            f"{med[(kind, level)]:.4f} | {'—' if d is None else f'{d:+.4f}'} | {verdict} |"
        )
    lines += [
        "",
        "> 判读阈值：|Δ|<0.10 可接受；0.10–0.20 平台需降权；≥0.20 必须向用户明示不确定。",
        "> 统计单位是**段**不是帧 —— 同一段相邻帧高度相关，别拿帧数当样本量。",
    ]
    out_dir.mkdir(parents=True, exist_ok=True)
    md = out_dir / "delta-summary.md"
    md.write_text("\n".join(lines) + "\n", encoding="utf-8")
    (out_dir / "delta-summary.json").write_text(
        json.dumps({f"{k[0]}-L{k[1]}": {"n": len(v), "median": med[k]} for k, v in groups.items()},
                   ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n".join(lines))
    log(f"已写出 {md}")
    return 0


# ---------------------------------------------------------------- 配置读取

def _key_from_env_files() -> str | None:
    """套件自己把 key 放在 `.env` 里（rh-ai-detector\\.env 的 RHAI_API_KEY）。
    读文件比每次手敲环境变量省事，而且 key 不出现在命令行历史里。"""
    base = ROOT / "鉴真模型"
    if not base.exists():
        return None
    names = ("RHAI_API_KEY", "RH_API_KEY", "SHENYING_RECHECK_KEY")
    for envf in sorted(base.rglob(".env")):
        try:
            text = envf.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            if k.strip().upper() in names:
                v = v.strip().strip('"').strip("'")
                if v:
                    return v
    return None


def resolve_key(cli_key: str | None) -> str:
    if cli_key:
        return cli_key
    for env in ("SHENYING_RECHECK_KEY", "RHAI_API_KEY", "RHAI_KEY"):
        v = os.environ.get(env)
        if v:
            return v
    k = _key_from_env_files()
    if k:
        return k
    if SERVER_YAML.exists():
        text = SERVER_YAML.read_text(encoding="utf-8", errors="replace")
        # 只取 recheck 段的 key（yaml 里唯一的裸 key 行）
        try:
            import yaml  # type: ignore
            cfg = yaml.safe_load(text) or {}
            k = ((cfg.get("recheck") or {}).get("key") or "").strip()
            if k:
                return str(k)
        except Exception:  # noqa: BLE001
            m = re.search(r"^recheck:\s*$.*?^\s+key:\s*[\"']?([^\"'\s]+)", text, re.S | re.M)
            if m:
                return m.group(1)
    die("拿不到 API key：请设 --key、或环境变量 SHENYING_RECHECK_KEY / RHAI_API_KEY、"
        "或确认 鉴真模型\\...\\rh-ai-detector\\.env 里的 RHAI_API_KEY、"
        "或 configs/server.yaml 的 recheck.key")
    return ""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="鉴真基线测试跑分器（raw / pipe 双列对照）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    ap.add_argument("--input", "-i", nargs="*", default=[], help="视频/图片/音频，或目录")
    ap.add_argument("--out", default=str(DEFAULT_OUT), help="CSV 输出目录")
    ap.add_argument("--url", default="http://127.0.0.1:10091", help="套件地址")
    ap.add_argument("--key", default=None, help="X-API-Key（默认从 env / server.yaml 读）")
    ap.add_argument("--fps", type=float, default=4.0, help="抽帧率（默认 4，与线上一致；0=逐帧）")
    ap.add_argument("--max-frames", type=int, default=240, help="单文件最多帧数")
    ap.add_argument("--workers", type=int, default=4, help="并发请求数")
    ap.add_argument("--summarize", action="store_true", help="只对已有 CSV 出 Δ 汇总")
    ap.add_argument("--dry-run", action="store_true", help="只列计划，不校验 key / 不调 API / 不写 CSV")
    args = ap.parse_args(argv)

    out_dir = Path(args.out)
    raw_dir = out_dir if args.summarize else out_dir

    if args.summarize:
        return summarize(raw_dir, ROOT / "鉴真基线测试" / "结果" / "汇总")

    if not args.input:
        ap.print_help()
        return 2

    inputs = list(iter_inputs(args.input))
    if not inputs:
        die("没有匹配到任何输入文件")

    if args.dry_run:
        for path in inputs:
            ext = path.suffix.lower()
            mode = ("image" if ext in IMAGE_EXT
                    else "video" if ext in VIDEO_EXT
                    else "audio" if ext in AUDIO_EXT
                    else "skip")
            log(f"[dry-run] {path.name}: {mode}")
        log(f"[dry-run] 共 {len(inputs)} 个输入；只列计划，未校验 key / 未调用 API / 未写 CSV")
        return 0

    key = resolve_key(args.key)
    scorer = Scorer(args.url, key)
    finder = FaceFinder()
    probe = GradeProbe()
    stats: list[RunStat] = []

    try:
        for path in inputs:
            ext = path.suffix.lower()
            try:
                if ext in IMAGE_EXT:
                    stats.append(run_image(path, finder, scorer, probe, out_dir, args.dry_run))
                elif ext in VIDEO_EXT:
                    stats.append(run_video(path, args.fps, finder, scorer, probe, out_dir,
                                           args.dry_run, args.workers, args.max_frames))
                elif ext in AUDIO_EXT:
                    stats.append(run_audio(path, scorer, out_dir, args.dry_run))
                else:
                    log(f"跳过不支持的扩展名：{path.name}")
            except SystemExit:
                raise
            except Exception as e:  # noqa: BLE001
                log(f"处理失败 {path.name}：{type(e).__name__}: {e}")
                stats.append(RunStat(file=path, mode="error", failed=1))
    finally:
        finder.close()

    log("—" * 52)
    for s in stats:
        tail = f" → {s.csv_path.name}" if s.csv_path else ""
        note = f"  ({'; '.join(s.notes)})" if s.notes else ""
        log(f"{s.file.name}: {s.mode} 帧={s.frames} 行={s.rows} 失败={s.failed}{tail}{note}")
    failed = sum(s.failed for s in stats)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
