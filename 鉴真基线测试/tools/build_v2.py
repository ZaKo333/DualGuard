#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""把 inbox 里的 247 条假样本 + 7 条 L0 真人，重编成 v2 交付集。

v2 相对 v1 的四项修正（依据 设计与开发文档 03 附 2 / 02）：

1. 帧率真值 **12.00 fps**（v1 被误封成 11.35，整批放慢 5.4%）
2. 双向 **CRF20 重编码**（真样本与假样本都过一遍，消掉"低码率=假"的捷径）
3. 补 `segment` / `clip_start_s`（来自 align_v4.csv 的时序对齐结果）
4. 新增 `face_source` / `voice_source` / `identity_consistent` 三列
   （"同身份 vs 跨身份"必须机器可读，不能只躺在 notes 自由文本里）

编码链：
  视频  PyAV(libx264, crf20, preset medium, yuv420p, 12fps)   ← 本机只有 PyAV 带 libx264
  音频  ffmpeg atempo=1.05362 回原速 + pcm_s16le/16k/mono（L0 不需要 atempo）
  封装  ffmpeg -c:v copy 合流 + faststart

踩过的坑（别改回去）：
  * PyAV 在 Windows 上用窄字符 fopen，含中文的路径直接 EINVAL(22)
    → 整条链路在 %TEMP% 下的 ASCII 工作目录里做，最后搬回中文路径
  * 源是 11.35fps，`frame.pts = None` 会让 mux 报 EINVAL
    → 逐帧重编号 + 显式 `frame.time_base = Fraction(1, 12)`

用法：
  python build_v2.py --limit 2                # 冒烟
  python build_v2.py --jobs 4                 # 全量（约 10 分钟）
  python build_v2.py --only FR --jobs 4       # 只做一组
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "鉴真基线测试"
INBOX = BASE / "视频" / "AI视频" / "AI视频" / "inbox"
L0_DIR = BASE / "视频" / "L0"
OUT_ROOT = BASE / "视频" / "v2"
ALIGN_CSV = BASE / "结果" / "验收" / "align_v4.csv"

FFMPEG = r"C:\Program Files\Topaz Labs LLC\Topaz Video AI\ffmpeg.exe"
FFPROBE = r"C:\Program Files\Topaz Labs LLC\Topaz Video AI\ffprobe.exe"

TARGET_FPS = 12.0
CRF = 20
PRESET = "medium"
# v1 按 11.35fps 封装：336 帧 → 29.60s，原速应为 28.00s。
# 还原用 atempo（保音高），不是重采样 = 12.00 / 11.35
ATEMPO = round(12.0 / 11.35, 5)
AUDIO_SR = 16000

MANIFEST_COLS = [
    "file", "orig_name", "sha256", "pair", "source_kind",
    "face_tool", "face_tool_ver", "voice_tool", "voice_tool_ver",
    "person", "segment", "clip_start_s", "derived_from",
    "face_source", "voice_source", "identity_consistent",
    "duration_s", "fps", "width", "height", "bitrate_kbps", "audio_sr",
    "enhanced", "notes",
]


# ------------------------------------------------------------------ 工具
def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


def probe(path: Path) -> dict:
    r = run([FFPROBE, "-v", "error", "-print_format", "json",
             "-show_streams", "-show_format", str(path)])
    if r.returncode != 0:
        raise RuntimeError(f"ffprobe 失败：{r.stderr.strip()[:300]}")
    data = json.loads(r.stdout)
    v = next((s for s in data["streams"] if s.get("codec_type") == "video"), {})
    a = next((s for s in data["streams"] if s.get("codec_type") == "audio"), {})
    num, den = (v.get("r_frame_rate") or "0/1").split("/")
    fps = float(num) / float(den) if float(den) else 0.0
    return {
        "fps": round(fps, 3),
        "duration_s": round(float(data["format"].get("duration") or 0.0), 3),
        "width": int(v.get("width") or 0),
        "height": int(v.get("height") or 0),
        "bitrate_kbps": round(float(data["format"].get("bit_rate") or 0.0) / 1000.0, 1),
        "acodec": a.get("codec_name"),
        "audio_sr": int(a.get("sample_rate") or 0),
    }


def encode_video(src: Path, dst: Path) -> int:
    """PyAV + libx264 重编视频轨（12fps 恒定，CRF20）。返回帧数。"""
    import av
    from fractions import Fraction

    tb = Fraction(1, int(TARGET_FPS))
    with av.open(str(src)) as inp:
        vs = inp.streams.video[0]
        out = av.open(str(dst), "w", format="mp4")
        try:
            os_ = out.add_stream("libx264", rate=int(TARGET_FPS))
            os_.width = vs.codec_context.width
            os_.height = vs.codec_context.height
            os_.pix_fmt = "yuv420p"
            os_.time_base = tb
            os_.options = {"crf": str(CRF), "preset": PRESET, "profile": "high"}
            n = 0
            for frame in inp.decode(vs):
                frame.pts = n
                frame.time_base = tb
                for pkt in os_.encode(frame):
                    out.mux(pkt)
                n += 1
            for pkt in os_.encode():
                out.mux(pkt)
        finally:
            out.close()
    return n


def mux_with_audio(video_only: Path, audio_src: Path, dst: Path, atempo) -> None:
    """合流：视频 copy，音频从 audio_src 取（必要时 atempo 回原速）。

    L0 的 mp4 只有视频轨（音轨在旁边的 .wav 里），所以音频源必须单独传，
    不能假设就在视频文件里。-shortest 用于把 L0 那 6.7s 尾音剪掉。
    """
    cmd = [FFMPEG, "-y", "-v", "error", "-i", str(video_only), "-i", str(audio_src),
           "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy"]
    if atempo:
        cmd += ["-af", f"atempo={atempo}"]
    cmd += ["-ar", str(AUDIO_SR), "-ac", "1", "-c:a", "pcm_s16le"]
    # 只有 L0 需要用 -shortest 把 6.7s 尾音剪掉；假样本音视频等长，
    # 加 -shortest 反而会吃掉最后一两帧（实测 336 → 334）
    if atempo is None:
        cmd += ["-shortest"]
    cmd += ["-movflags", "+faststart", str(dst)]
    r = run(cmd)
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg 合流失败：{r.stderr.strip()[:300]}")


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ------------------------------------------------------------------ 身份推导
RE_SOURCE_FACE = re.compile(r"source_face=(p\d{2})")
RE_VOICE_TO = re.compile(r"voice swapped to (p\d{2})")
RE_FACE_VOICE = re.compile(r"face=(p\d{2})\s+voice=(p\d{2})")
RE_AUDIO_FROM = re.compile(r"audio from (p\d{2})")


def identity(row: dict):
    """返回 (face_source, voice_source, identity_consistent)。

    face_source / voice_source = 画面里这张脸是谁 / 这段声音是谁，写 `p0x`；
    不可比时写 `tts` / `unk`。identity_consistent 取 True / False / unk。
    """
    person = (row.get("person") or "").strip()
    notes = (row.get("notes") or "").strip()
    ftool = (row.get("face_tool") or "").strip()
    vtool = (row.get("voice_tool") or "").strip()

    # 1) 脸和声同时换：notes 里直接写了双方是谁
    m = RE_FACE_VOICE.search(notes)
    if m:
        f, v = m.group(1), m.group(2)
        return f, v, ("True" if f == v else "False")

    # 2) 嘴形重绘 + 换声（脸没换、声换了）
    if ftool == "lip" and vtool != "na":
        m = RE_VOICE_TO.search(notes)
        v = m.group(1) if m else "unk"
        return person, v, ("unk" if v == "unk" else ("True" if v == person else "False"))

    # 3) 只换声：画面是本人，声换成别人 / TTS
    if ftool == "na" and vtool != "na":
        if vtool == "unk" or "TTS" in notes.upper():
            return person, "tts", "False"
        m = RE_VOICE_TO.search(notes)
        v = m.group(1) if m else "unk"
        return person, v, ("unk" if v == "unk" else ("True" if v == person else "False"))

    # 4) 只换脸：声音是原声，脸可能换成别人
    if ftool != "na" and vtool == "na":
        m = RE_AUDIO_FROM.search(notes)
        if m:                                   # 口型重绘 + 借别人的真人音轨
            return person, m.group(1), "False"
        m = RE_SOURCE_FACE.search(notes)
        if not m:                               # MuseTalk 只改嘴，身份没动
            return person, person, "True"
        f = m.group(1)
        if "cross_gender" in notes:
            return f, person, "False"
        return f, person, ("True" if f == person else "False")

    return "unk", "unk", "unk"


# ------------------------------------------------------------------ 主流程
def load_align() -> dict:
    if not ALIGN_CSV.exists():
        return {}
    with open(ALIGN_CSV, encoding="utf-8-sig") as fh:
        return {r["orig_name"]: r for r in csv.DictReader(fh)}


def do_one(job: dict) -> dict:
    src = Path(job["src"])
    dst = Path(job["dst"])
    dst.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.time()

    # --reuse：媒体已就绪，只重新探测 + 重写 manifest（改列/改对齐时用，省 6 分钟）
    if job.get("reuse") and dst.exists() and dst.stat().st_size > 0:
        try:
            info = probe(dst)
            row = dict(job["row"])
            row.update({
                "file": dst.name,
                "sha256": sha256(dst),
                "duration_s": info["duration_s"],
                "fps": info["fps"],
                "width": info["width"],
                "height": info["height"],
                "bitrate_kbps": info["bitrate_kbps"],
                "audio_sr": info["audio_sr"],
            })
            row["_ok"] = True
            row["_frames"] = "-"
            row["_secs"] = round(time.time() - t0, 2)
            return row
        except Exception as exc:                # noqa: BLE001
            return {"file": src.name, "_ok": False,
                    "_err": f"reuse/probe {type(exc).__name__}: {exc}",
                    "_secs": round(time.time() - t0, 1)}

    work = Path(tempfile.mkdtemp(prefix="dgv2_"))
    try:
        src_local = work / ("src" + src.suffix)
        shutil.copyfile(str(src), str(src_local))
        audio_src = src_local
        if job.get("audio_src"):
            audio_src = work / ("audio" + Path(job["audio_src"]).suffix)
            shutil.copyfile(str(job["audio_src"]), str(audio_src))
        enc = work / "video.mp4"
        n = encode_video(src_local, enc)
        out = work / "out.mp4"
        mux_with_audio(enc, audio_src, out, job["atempo"])
        shutil.move(str(out), str(dst))
        info = probe(dst)
        row = dict(job["row"])
        row.update({
            "file": dst.name,
            "sha256": sha256(dst),
            "duration_s": info["duration_s"],
            "fps": info["fps"],
            "width": info["width"],
            "height": info["height"],
            "bitrate_kbps": info["bitrate_kbps"],
            "audio_sr": info["audio_sr"],
        })
        row["_ok"] = True
        row["_frames"] = n
        row["_secs"] = round(time.time() - t0, 1)
        return row
    except Exception as exc:                    # noqa: BLE001
        return {"file": src.name, "_ok": False,
                "_err": f"{type(exc).__name__}: {exc}",
                "_secs": round(time.time() - t0, 1)}
    finally:
        shutil.rmtree(str(work), ignore_errors=True)


def build_jobs(only, limit):
    align = load_align()
    jobs = []

    # ---- 真人 L0：只统一到 CRF20/12fps，不动音频
    if not only or only == "L0":
        for src in sorted(L0_DIR.glob("L0-*.mp4")):
            m = re.search(r"-(p\d{2})", src.name)
            person = m.group(1) if m else "unk"
            jobs.append({
                "src": src, "dst": OUT_ROOT / "L0" / src.name, "atempo": None,
                "audio_src": src.with_suffix(".wav"),
                "row": {
                    "file": src.name, "orig_name": src.name, "sha256": "",
                    "pair": "", "source_kind": "real",
                    "face_tool": "na", "face_tool_ver": "",
                    "voice_tool": "na", "voice_tool_ver": "",
                    "person": person, "segment": "s1", "clip_start_s": "0.0",
                    "derived_from": "",
                    "face_source": person, "voice_source": person,
                    "identity_consistent": "True",
                    "duration_s": "", "fps": "", "width": "", "height": "",
                    "bitrate_kbps": "", "audio_sr": "",
                    "enhanced": "False", "notes": "L0 真人参考（未施加任何伪装）",
                },
            })

    man = INBOX / "manifest.csv"
    if not man.exists():
        raise SystemExit(f"缺 {man}")
    with open(man, encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    for r in rows:
        group = r["file"].split("-")[0]
        if only and only != group:
            continue
        ar = align.get(r["file"]) or align.get(r["orig_name"], {})
        fs, vs, ic = identity(r)
        seg = (ar.get("segment") or r.get("segment") or "").strip() or "x"
        clip_start = (ar.get("clip_start_s") or "").strip()
        if not clip_start and (ar.get("offset_frames") or "").strip():
            try:
                clip_start = f"{float(ar['offset_frames']) / TARGET_FPS:.3f}"
            except ValueError:
                clip_start = ""
        job_row = {
            "file": r["file"], "orig_name": r["orig_name"], "sha256": "",
            "pair": r.get("pair", ""), "source_kind": "fake",
            "face_tool": r.get("face_tool", ""), "face_tool_ver": r.get("face_tool_ver", ""),
            "voice_tool": r.get("voice_tool", ""), "voice_tool_ver": r.get("voice_tool_ver", ""),
            "person": r.get("person", ""),
            "segment": seg, "clip_start_s": clip_start,
            "derived_from": r.get("derived_from", ""),
            "face_source": fs, "voice_source": vs, "identity_consistent": ic,
            "duration_s": "", "fps": "", "width": "", "height": "",
            "bitrate_kbps": "", "audio_sr": "",
            "enhanced": r.get("enhanced", ""), "notes": r.get("notes", ""),
        }
        jobs.append({
            "src": INBOX / group / r["file"],
            "dst": OUT_ROOT / group / r["file"],
            "atempo": ATEMPO,
            "row": job_row,
        })

    missing = [j for j in jobs if not Path(j["src"]).exists()]
    if missing:
        for j in missing[:5]:
            print(f"[缺源] {j['src']}")
        raise SystemExit(f"{len(missing)} 条源文件不存在")
    return jobs[:limit] if limit else jobs


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--jobs", type=int, default=1)
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--only", default=None, help="L0 / FR / RF / FF")
    ap.add_argument("--reuse", action="store_true", help="媒体已在，只重写 manifest")
    ap.add_argument("--out-csv", default=str(OUT_ROOT / "manifest_v2.csv"))
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    if not Path(FFMPEG).exists():
        raise SystemExit(f"缺 ffmpeg：{FFMPEG}")
    jobs = build_jobs(args.only, args.limit)
    if args.reuse:
        for j in jobs:
            j["reuse"] = True
    print(f"待处理 {len(jobs)} 条，并发 {args.jobs}，输出 {OUT_ROOT}")
    if args.dry_run:
        for j in jobs[:12]:
            print("  ", j["src"].name, "->", j["dst"].relative_to(ROOT))
        return 0

    t0 = time.time()
    done = []
    with ThreadPoolExecutor(max_workers=args.jobs) as ex:
        futs = {ex.submit(do_one, j): j for j in jobs}
        for i, fut in enumerate(as_completed(futs), 1):
            row = fut.result()
            done.append(row)
            if row.get("_ok"):
                print(f"[{i}/{len(jobs)}] {row['file']}  帧={row['_frames']} "
                      f"{row['fps']}fps {row['bitrate_kbps']}kbps {row['_secs']}s", flush=True)
            else:
                print(f"[{i}/{len(jobs)}] 失败 {row['file']}  {row.get('_err')}", flush=True)

    ok = [r for r in done if r.get("_ok")]
    bad = [r for r in done if not r.get("_ok")]
    order = {j["dst"].name: i for i, j in enumerate(jobs)}
    ok.sort(key=lambda r: order.get(r["file"], 10 ** 9))

    out_csv = Path(args.out_csv)
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    with open(out_csv, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=MANIFEST_COLS, extrasaction="ignore")
        w.writeheader()
        for r in ok:
            w.writerow(r)

    print(f"\n完成 {len(ok)}/{len(jobs)}，失败 {len(bad)}，用时 {round(time.time() - t0, 1)}s")
    print(f"manifest -> {out_csv}")
    if bad:
        print("失败清单：")
        for b in bad[:20]:
            print("  ", b["file"], b.get("_err"))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
