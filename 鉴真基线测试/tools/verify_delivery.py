#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""验收 AI 假样本交付包（按《05-假数据集交付规范》v1.0 §8 自查清单）

只读：不改动交付的任何文件。产物写到 鉴真基线测试\结果\验收\。

用法：
    python 鉴真基线测试\tools\verify_delivery.py
    python 鉴真基线测试\tools\verify_delivery.py --inbox <dir> --l0 <dir>

检查项：
  1 命名正则（§2.3）            2 文件可解码 + ffprobe 层级信息（§3）
  3 编码 / 帧率 / 分辨率（§3）   4 人脸存在与尺寸（§4）
  5 音频采样率与是否有人声（§3） 6 sha256 去重
  7 manifest 与实物对账（§5）    8 excluded 覆盖度（§7）
  9 与 L0 真样本的码率/帧率/人脸尺寸偏差
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import cv2
import numpy as np

WORKSPACE = Path(__file__).resolve().parents[2]
DEFAULT_INBOX = WORKSPACE / "鉴真基线测试" / "视频" / "AI视频" / "AI视频" / "inbox"
DEFAULT_OUT = WORKSPACE / "鉴真基线测试" / "结果" / "验收"
DEFAULT_L0 = WORKSPACE / "鉴真基线测试" / "视频" / "L0"
YUNET = WORKSPACE / "素材与源码" / "models" / "yunet.onnx"
FFMPEG_CANDIDATES = [
    r"C:\Program Files\Topaz Labs LLC\Topaz Video AI\ffmpeg.exe",
    r"E:\WORK\工具\zip\ffmpeg\bin\ffmpeg.exe",
]

NAME_RE = re.compile(
    r"^(FR|RF|FF)-(dlc|insw|lip|rig|na|unk)-(rvc|gptsov|cosy|na|unk)"
    r"-(p\d{2}|ext\d{3})-(s[1-4]|x)-[0-9a-f]{6}\.mp4$"
)
PAIRS = ("FR", "RF", "FF")

# 规范 §3 允许的取值
FPS_TOL = 0.05


def find_ffmpeg() -> str | None:
    for c in FFMPEG_CANDIDATES:
        if Path(c).exists():
            return c
    return shutil.which("ffmpeg")


def sha256_of(p: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def parse_ffmpeg(path: Path, ffmpeg: str | None) -> dict:
    """一次调用同时拿流信息与音量统计。解析不了就返回空。"""
    info: dict = {}
    if not ffmpeg:
        return info
    cmd = [ffmpeg, "-hide_banner", "-i", str(path), "-vn",
           "-af", "volumedetect", "-f", "null", "-"]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=120,
                             encoding="utf-8", errors="replace").stderr
    except Exception as e:  # noqa: BLE001
        info["probe_error"] = str(e)
        return info

    m = re.search(r"Stream #0:0.*?: Video: (\w+).*?, (\w+)[\s,]*(?:\(|,|$)", out)
    if m:
        info["v_codec"] = m.group(1)
        info["v_pix_fmt"] = m.group(2)
    else:
        m = re.search(r"Video: (\w+)[^,]*", out)
        if m:
            info["v_codec"] = m.group(1)
        m2 = re.search(r"Video: .*?, (yuv\w+|gbrp\w*|gray)", out)
        if m2:
            info["v_pix_fmt"] = m2.group(1)

    m = re.search(r"(\d+\.?\d*)\s*fps", out)
    if m:
        info["v_fps"] = float(m.group(1))

    m = re.search(r"bitrate:\s*(\d+)\s*kb/s", out)
    if m:
        info["bitrate_kbps"] = int(m.group(1))

    m = re.search(r"Audio: (\w+)[^\n]*?, (\d+) Hz, (mono|stereo|[\d.]+\(?.*?\))", out)
    if m:
        info["a_codec"] = m.group(1)
        info["a_sr"] = int(m.group(2))
        ch = m.group(3)
        info["a_ch"] = 1 if ch.startswith("mono") else (2 if ch.startswith("stereo") else None)
    elif "Audio:" not in out:
        info["a_codec"] = "none"

    m = re.search(r"mean_volume:\s*(-?[\d.]+) dB", out)
    if m:
        info["mean_db"] = float(m.group(1))
    m = re.search(r"max_volume:\s*(-?[\d.]+) dB", out)
    if m:
        info["max_db"] = float(m.group(1))
    return info


def probe_video(path: Path) -> dict:
    """用 cv2 取帧率、帧数、分辨率，并在 25/50/75% 处抽 3 帧测人脸。"""
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        return {"open_fail": True}
    fps = cap.get(cv2.CAP_PROP_FPS) or 0.0
    n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
    res = {"v_fps_cv": fps, "v_frames": n, "w": w, "h": h}
    cap.release()
    return res


def face_stats(frames: list[np.ndarray], detector, w: int, h: int) -> dict:
    heights, found = [], 0
    for fr in frames:
        if fr is None:
            continue
        detector.setInputSize((fr.shape[1], fr.shape[0]))
        try:
            _, faces = detector.detect(fr)
        except cv2.error:
            faces = None
        if faces is None or len(faces) == 0:
            continue
        found += 1
        # 取面积最大的那张脸
        areas = [f[2] * f[3] for f in faces]
        best = faces[int(np.argmax(areas))]
        heights.append(float(best[3]))
    out = {"frames_checked": len([f for f in frames if f is not None]),
           "faces_found": found}
    if heights:
        out["face_px"] = round(float(np.median(heights)), 1)
        out["face_ratio"] = round(out["face_px"] / h, 4) if h else None
    return out


def read_manifest(p: Path) -> tuple[list[dict], list[str]]:
    with p.open("r", encoding="utf-8-sig", newline="") as f:
        r = csv.DictReader(f)
        rows = list(r)
        return rows, list(r.fieldnames or [])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--inbox", default=str(DEFAULT_INBOX))
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--l0", default=str(DEFAULT_L0))
    ap.add_argument("--frames", type=int, default=3)
    args = ap.parse_args()

    inbox = Path(args.inbox)
    outdir = Path(args.out)
    outdir.mkdir(parents=True, exist_ok=True)
    if not inbox.is_dir():
        print(f"[FAIL] inbox 不存在：{inbox}")
        return 2

    ffmpeg = find_ffmpeg()
    print(f"ffmpeg: {ffmpeg or '（未找到，跳过容器层信息）'}")

    # YuNet：中文路径会让 create 静默降级成 Haar，先复制到 ASCII 临时路径
    det = None
    if YUNET.exists():
        tmp = Path(tempfile.gettempdir()) / "verify_yunet.onnx"
        shutil.copyfile(YUNET, tmp)
        det = cv2.FaceDetectorYN.create(str(tmp), "", (320, 320), 0.6, 0.3, 5000)
        print(f"YuNet: {tmp}")
    else:
        print(f"[WARN] 找不到 {YUNET}，跳过人脸检查")

    files: list[Path] = []
    for pr in PAIRS:
        d = inbox / pr
        if d.is_dir():
            files += sorted(d.glob("*.mp4"))
    files = [f for f in files if f.is_file()]
    stray = [f for f in inbox.rglob("*.mp4") if f.parent.name not in PAIRS]
    print(f"inbox 内 mp4：{len(files)} 条（FR/RF/FF 三目录）+ 散落 {len(stray)} 条")

    rows: list[dict] = []
    problems: list[str] = []
    for i, f in enumerate(files, 1):
        rel = f.relative_to(inbox).as_posix()
        rec: dict = {"file": rel, "size_mb": round(f.stat().st_size / 1024 / 1024, 2)}
        if not NAME_RE.match(f.name):
            rec["name_ok"] = False
            problems.append(f"命名不合规：{rel}")
        else:
            rec["name_ok"] = True
        m = NAME_RE.match(f.name)
        if m:
            rec.update(pair=m.group(1), face_tool=m.group(2), voice_tool=m.group(3),
                       person=m.group(4), segment=m.group(5))

        rec["sha256"] = sha256_of(f)

        v = probe_video(f)
        rec.update(v)
        if v.get("open_fail"):
            problems.append(f"打不开：{rel}")
        else:
            cap = cv2.VideoCapture(str(f))
            n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            picks = []
            for k in range(args.frames):
                idx = int(n * (k + 0.5) / args.frames) if n else 0
                cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
                ok, fr = cap.read()
                picks.append(fr if ok else None)
            cap.release()
            if det is not None:
                rec.update(face_stats(picks, det, v.get("w") or 0, v.get("h") or 0))
            if n and rec.get("v_fps_cv"):
                rec["duration_s"] = round(n / rec["v_fps_cv"], 2)

        rec.update(parse_ffmpeg(f, ffmpeg))
        rows.append(rec)
        if i % 25 == 0 or i == len(files):
            print(f"  {i}/{len(files)} …")

    # ---- manifest 对账 ----
    manifest, cols = [], []
    mpath = inbox / "manifest.csv"
    if mpath.exists():
        manifest, cols = read_manifest(mpath)
    mf_by_file = {r.get("file", ""): r for r in manifest}

    # manifest 里的 file 列是不带目录的文件名，这里统一按 basename 对账
    ok_names = {r["file"].rsplit("/", 1)[-1] for r in rows if r.get("name_ok")}
    mf_names = set(mf_by_file)
    missing_in_manifest = sorted(ok_names - mf_names)
    missing_on_disk = sorted(mf_names - ok_names)

    sha_mismatch, claim_mismatch = [], []
    for r in rows:
        m = mf_by_file.get(r["file"].rsplit("/", 1)[-1])
        if not m:
            continue
        if m.get("sha256") and m["sha256"].lower() != r["sha256"]:
            sha_mismatch.append(r["file"])
        for claim, real, tol in (("fps", "v_fps_cv", 0.2),
                                 ("duration_s", "duration_s", 0.5)):
            try:
                cv = float(m.get(claim) or "nan")
            except ValueError:
                continue
            rv = r.get(real)
            if rv is None or not np.isfinite(cv):
                continue
            if abs(cv - float(rv)) > tol:
                claim_mismatch.append((r["file"], claim, m.get(claim), rv))
        try:
            mb = float(m.get("bitrate_kbps") or "nan")
            rb = r.get("bitrate_kbps")
            if rb and np.isfinite(mb) and abs(mb - rb) / max(rb, 1) > 0.25:
                claim_mismatch.append((r["file"], "bitrate_kbps", m.get("bitrate_kbps"), rb))
        except ValueError:
            pass

    # ---- 编码/规格统计 ----
    def dist(key: str) -> dict:
        vals = [r.get(key) for r in rows if r.get(key) is not None]
        return {"n": len(vals), "min": min(vals), "max": max(vals),
                "median": round(float(np.median(vals)), 3)} if vals else {}

    dupes: dict[str, list[str]] = {}
    for r in rows:
        dupes.setdefault(r["sha256"], []).append(r["file"])
    dup_groups = {k: v for k, v in dupes.items() if len(v) > 1}

    silent = [r["file"] for r in rows
              if r.get("mean_db") is not None and r["mean_db"] < -50]
    no_audio = [r["file"] for r in rows if r.get("a_codec") == "none"]
    no_face = [r["file"] for r in rows if (r.get("faces_found") or 0) == 0]
    small_face = [r["file"] for r in rows
                  if r.get("face_px") and r["face_px"] < 160]
    low_bitrate = [r["file"] for r in rows
                   if r.get("bitrate_kbps") and r["bitrate_kbps"] < 800]

    # ---- L0 对照 ----
    l0_rows = []
    l0dir = Path(args.l0)
    if l0dir.is_dir():
        for f in sorted(l0dir.glob("*.mp4")):
            v = probe_video(f)
            info = parse_ffmpeg(f, ffmpeg)
            l0_rows.append({"file": f.name, **v, **info,
                            "size_mb": round(f.stat().st_size / 1024 / 1024, 2)})

    # ---- 写 CSV ----
    fields = ["file", "pair", "face_tool", "voice_tool", "person", "segment", "name_ok",
              "size_mb", "sha256", "v_fps_cv", "v_fps", "v_frames", "w", "h",
              "duration_s", "bitrate_kbps", "v_codec", "v_pix_fmt", "a_codec", "a_sr", "a_ch",
              "mean_db", "max_db", "frames_checked", "faces_found", "face_px", "face_ratio"]
    csv_path = outdir / "verify.csv"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)

    # ---- 汇总 JSON ----
    def dist_where(key: str, pred) -> dict:
        vals = [r.get(key) for r in rows if r.get(key) is not None and pred(r)]
        return {"n": len(vals), "min": min(vals), "max": max(vals),
                "median": round(float(np.median(vals)), 1)} if vals else {}

    short = [r["file"] for r in rows
             if r.get("duration_s") is not None and r["duration_s"] < 8.0]

    summary = {
        "inbox": str(inbox),
        "n_files": len(rows),
        "n_by_pair": {p: sum(1 for r in rows if r.get("pair") == p) for p in PAIRS},
        "bitrate_kbps": dist("bitrate_kbps"),
        "bitrate_by_pair": {p: dist_where("bitrate_kbps",
                                          lambda r, p=p: r.get("pair") == p)
                            for p in PAIRS},
        "face_px_by_pair": {p: dist_where("face_px",
                                          lambda r, p=p: r.get("pair") == p)
                            for p in PAIRS},
        "duration_under_8s": len(short),
        "manifest_rows": len(manifest),
        "manifest_cols": cols,
        "excluded_rows": len(read_manifest(inbox / "excluded.csv")[0])
                          if (inbox / "excluded.csv").exists() else None,
        "name_ok": sum(1 for r in rows if r.get("name_ok")),
        "fps": dist("v_fps_cv"), "duration_s": dist("duration_s"),
        "face_px": dist("face_px"), "face_ratio": dist("face_ratio"),
        "mean_db": dist("mean_db"),
        "pix_fmt": sorted({str(r.get("v_pix_fmt")) for r in rows}),
        "v_codec": sorted({str(r.get("v_codec")) for r in rows}),
        "a_codec": sorted({str(r.get("a_codec")) for r in rows}),
        "a_sr": sorted({r.get("a_sr") for r in rows if r.get("a_sr")}),
        "a_ch": sorted({r.get("a_ch") for r in rows if r.get("a_ch")}),
        "missing_in_manifest": len(missing_in_manifest),
        "missing_on_disk": len(missing_on_disk),
        "sha_mismatch": len(sha_mismatch),
        "claim_mismatch": len(claim_mismatch),
        "dup_groups": len(dup_groups),
        "dup_files": sum(len(v) for v in dup_groups.values()),
        "no_audio": len(no_audio), "silent": len(silent),
        "no_face": len(no_face), "small_face_lt160": len(small_face),
        "low_bitrate_lt800": len(low_bitrate),
        "l0": [{"file": r["file"], "fps": r.get("v_fps_cv"), "h": r.get("h"),
                "bitrate_kbps": r.get("bitrate_kbps"), "size_mb": r.get("size_mb")}
               for r in l0_rows],
    }
    (outdir / "verify_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n===== 汇总 =====")
    print(json.dumps({k: v for k, v in summary.items() if k != "l0"},
                     ensure_ascii=False, indent=2))
    print(f"\n逐条结果：{csv_path}")
    print(f"汇总 JSON：{outdir / 'verify_summary.json'}")
    if problems:
        print(f"硬问题 {len(problems)} 条：")
        for p in problems[:20]:
            print("  -", p)
    return 0


if __name__ == "__main__":
    sys.exit(main())
