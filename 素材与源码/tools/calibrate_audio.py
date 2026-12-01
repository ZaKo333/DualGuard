"""用会议域真人录音标定音频门限（`fusion.audio_ai_threshold`）。

为什么要重标：tropa 在**干净数据**上给真人 0.008，但同一句话经过腾讯会议
（H.264 音轨 + 系统回环 + 重采样）之后给到 0.90~0.97。这不是模型坏了，是
域失配——训练/评测的音频分布和"我们实际喂进去的音频"不是同一个分布。
所以门限不能从论文或干净域抄，只能从**我们自己的会议链路**量出来。

做法：
    * 输入 `鉴真基线测试\\视频\\L0\\*.wav`（真人，会议回环录的，16k 单声道）；
    * 每段均匀取若干 4.04s 窗口（tropa 的固定输入长度），跳过静音窗；
    * 电平归一化到 -6 dBFS（与线上 `_normalize_gain` 同一条路径，不能只用干净音频）；
    * 调上游 `/api/v1/detect/voice`，收 p_fake；
    * 输出分位数、直方图，以及一个**保守门限**建议（p99.9 + 余量）。

用法：
    python tools\\calibrate_audio.py                 # 默认 7 条 L0，每段 6 窗
    python tools\\calibrate_audio.py --per-clip 10   # 多取几窗，慢但更稳

产物：
    鉴真基线测试\\统计\\音频-真人分布.csv    每窗一行
    控制台同时打印建议门限
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server.core.audio_recheck import (  # noqa: E402
    MODEL_WINDOW_SAMPLES,
    RemoteAudioRecheck,
    SR,
    _normalize_gain,
    voiced_stats,
)

DATA = ROOT.parent / "鉴真基线测试"
VIDEO_L0 = DATA / "视频" / "L0"
OUT_DIR = DATA / "统计"
OUT_CSV = OUT_DIR / "音频-真人分布.csv"


def read_secrets() -> dict[str, str]:
    """从 secrets.bat 里挖出 key 与上游地址（gbk，值可能带引号）。"""
    p = ROOT / "secrets.bat"
    out: dict[str, str] = {}
    if not p.exists():
        return out
    text = p.read_text(encoding="gbk", errors="replace")
    for m in re.finditer(r'set\s+"?([A-Z_]+)=([^"\r\n]*)"?', text, re.IGNORECASE):
        out[m.group(1).upper()] = m.group(2).strip()
    return out


def read_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        if w.getnchannels() != 1 or w.getsampwidth() != 2:
            raise ValueError(f"{path.name}: 只收 16bit 单声道，实际 {w.getnchannels()}ch/{w.getsampwidth()*8}bit")
        if w.getframerate() != SR:
            raise ValueError(f"{path.name}: 需要 {SR}Hz，实际 {w.getframerate()}Hz")
        return np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").copy()


def windows_of(pcm: np.ndarray, per_clip: int, min_voiced: float) -> list[np.ndarray]:
    """均匀取若干"像在说话"的窗口。窗口不重叠，避免同一句话被当成多个样本。"""
    win = MODEL_WINDOW_SAMPLES
    if pcm.size < win:
        return []
    spots = np.linspace(0, pcm.size - win, num=max(1, per_clip), dtype=int)
    picked: list[np.ndarray] = []
    for start in spots:
        chunk = pcm[int(start): int(start) + win]
        ratio, db = voiced_stats(chunk)
        if ratio >= min_voiced and db > -55.0:
            picked.append(chunk)
    return picked


def pct(values: list[float], q: float) -> float:
    return float(np.percentile(np.array(values), q)) if values else float("nan")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--per-clip", type=int, default=6)
    ap.add_argument("--key", default="")
    ap.add_argument("--gen-url", default="")
    ap.add_argument("--min-voiced", type=float, default=0.15)
    ap.add_argument("--out", default=str(OUT_CSV))
    args = ap.parse_args()

    sec = read_secrets()
    key = args.key or sec.get("SHENYING_RECHECK_KEY", "")
    url = args.gen_url or "http://127.0.0.1:20091"
    if not key:
        print("[FAIL] 没找到 SHENYING_RECHECK_KEY（在 素材与源码\\secrets.bat）")
        return 2

    wavs = sorted(VIDEO_L0.glob("*.wav"))
    if not wavs:
        print(f"[FAIL] {VIDEO_L0} 里没有 wav")
        return 2
    print(f"样本 {len(wavs)} 条，每段取 {args.per_clip} 窗，上游 {url}")

    backend = RemoteAudioRecheck(url, key=key, timeout_s=30.0)
    rows: list[dict] = []
    for wav in wavs:
        pcm = read_wav(wav)
        chunks = windows_of(pcm, args.per_clip, args.min_voiced)
        ps: list[float] = []
        for i, chunk in enumerate(chunks):
            norm = _normalize_gain(chunk)
            oc = backend.analyze(norm.tobytes(), SR)
            rows.append({
                "clip": wav.stem,
                "window": i,
                "p_fake": "" if oc.p_fake is None else round(float(oc.p_fake), 4),
                "verdict": oc.verdict,
                "windows": oc.windows,
                "latency_ms": round(oc.latency_ms, 0),
                "note": oc.note,
            })
            if oc.p_fake is not None:
                ps.append(float(oc.p_fake))
            print(f"  {wav.stem} #{i}: p_fake={oc.p_fake} {oc.verdict} ({oc.latency_ms:.0f}ms)", flush=True)
        if ps:
            print(f"  -> {wav.stem}: n={len(ps)} 中位 {pct(ps,50):.3f} 最大 {max(ps):.3f}", flush=True)

    valid = [float(r["p_fake"]) for r in rows if r["p_fake"] != ""]
    if not valid:
        print("[FAIL] 一条有效结论都没有（检查上游 key / 端口）")
        return 1

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    with open(args.out, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    print("\n=== 会议域真人（tropa）===")
    print(f"窗口数 {len(valid)}")
    for q in (50, 75, 90, 95, 99, 99.9):
        print(f"  p{q:<4} {pct(valid, q):.4f}")
    print(f"  max  {max(valid):.4f}")
    # 门限建议：真人高端再留一点余量。取 p99.9 与 max 的较大者 +0.002，
    # 并向上取到 3 位小数；同时不低于 0.95（否则等于把音频整路又关掉）。
    hi = max(pct(valid, 99.9), max(valid))
    suggest = min(0.999, max(0.95, round(hi + 0.002, 3)))
    print(f"\n建议 fusion.audio_ai_threshold = {suggest}")
    print(f"（真人 p99.9={pct(valid,99.9):.4f} max={max(valid):.4f}，取较大者 +0.002）")
    print(f"明细 {args.out}")
    print(json.dumps({"n": len(valid), "suggest": suggest,
                      "max": max(valid), "p99": pct(valid, 99)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    raise SystemExit(main())
