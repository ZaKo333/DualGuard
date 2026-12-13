"""幕5A 的地基实验：单句时长 × 上游判定（tropa 固定 4.04 秒窗口到底要多少语音才够）。

问题（2号 12-12 21:35 议题 / 1号 21:40 第二步）：
    "每句说完就直判"里的一句话通常只有 1~2 秒，而 tropa 的输入写死 64600 样本 = 4.04 秒
    （server/core/audio_recheck.py:38 MODEL_WINDOW_SAMPLES）。
    7.39 秒整段直调是 p=0.9987，但 1.5 秒呢？这决定 A 方案成不成立。

三臂（同一段语音、同一批截断位置，只改"补多长"）：
    raw  —— 只送这一段（<64600 样本），看上游接不接受、给什么分
    pad  —— 尾部零补齐到 64600（模拟"说完就送、静音补满"）
    tail —— 以这段的右界为准往前取 4.04 秒（1号 倾向的"句尾对齐"，不足则前补零）

用法：
    python 程序/tools/probe_audio_sentence_scan.py                # 全量
    python 程序/tools/probe_audio_sentence_scan.py --quick        # 少样本
产物：
    鉴真基线测试/结果/验收/audio-sentence-scan.csv         每次调用一行
    鉴真基线测试/结果/验收/audio-sentence-scan.json        汇总
    鉴真基线测试/结果/验收/audio-raw-json-7s.json          一次上游原始 JSON（给 1号 取证）
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import sys
import time
import urllib.error
import urllib.request
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "程序"))

from server.core.audio_recheck import (  # noqa: E402
    MODEL_WINDOW_SAMPLES, SR, _normalize_gain, wav_bytes,
)

OUT = ROOT / "鉴真基线测试" / "结果" / "验收"
AI_WAV = ROOT / "_qa" / "demo" / "合成声-领导转账.wav"
HU_WAV = ROOT / "_qa" / "demo" / "真人-正常.wav"
DURATIONS = [1.5, 2.0, 3.0, 4.04, 7.0]
HU_DURATIONS = [1.5, 2.0, 4.04]


def api_key() -> str:
    bat = ROOT / "程序" / "secrets.bat"
    try:
        txt = bat.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    m = re.search(r'set\s+"SHENYING_AUDIO_RECHECK_KEY=([^"]+)"', txt)
    return m.group(1) if m else ""


def load16(path: Path, sr: int = SR) -> np.ndarray:
    """读成 16k 单声道 int16（线性重采样，够用：tropa 内部还会再规范化）。"""
    with wave.open(str(path), "rb") as w:
        ch, sw, src_sr, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        raw = w.readframes(n)
    if sw != 2:
        raise SystemExit(f"{path.name}: 只支持 16-bit PCM（现为 {sw * 8} bit）")
    x = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    if src_sr != sr:
        idx = np.arange(int(len(x) * sr / src_sr), dtype=np.float64) * (src_sr / sr)
        x = np.interp(idx, np.arange(len(x)), x)
    return np.clip(x * 32767.0, -32768, 32767).astype(np.int16)


def cut(x: np.ndarray, seconds: float, frac: float) -> np.ndarray:
    n = max(1, int(round(seconds * SR)))
    if n >= len(x):
        return x.copy()
    start = int(round((len(x) - n) * frac))
    return x[start:start + n]


def arm_pad(seg: np.ndarray) -> np.ndarray:
    if len(seg) >= MODEL_WINDOW_SAMPLES:
        return seg
    return np.concatenate([seg, np.zeros(MODEL_WINDOW_SAMPLES - len(seg), dtype=np.int16)])


def arm_tail(x: np.ndarray, seconds: float, frac: float) -> np.ndarray:
    """右界对齐：取"这段的结尾"往前 4.04 秒（前面可以是真的上一句，不足则补零）。"""
    n = max(1, int(round(seconds * SR)))
    end = int(round((len(x) - n) * frac)) + n
    beg = end - MODEL_WINDOW_SAMPLES
    left = max(0, -beg)
    seg = x[max(0, beg):end]
    if left:
        seg = np.concatenate([np.zeros(left, dtype=np.int16), seg])
    return arm_pad(seg)


def parse(resp: dict) -> dict:
    data = resp.get("data") or resp
    st = data.get("stages") or {}
    heavy = (st.get("voice_heavy") or {}).get("p_fake")
    light_obj = st.get("voice_light") or {}
    light = light_obj.get("p_fake_max")
    if light is None:
        light = light_obj.get("p_fake")
    p = heavy if heavy is not None else light
    return {
        "p": None if p is None else round(float(p), 4),
        "heavy": None if heavy is None else round(float(heavy), 4),
        "light": None if light is None else round(float(light), 4),
        "verdict": str(data.get("final_verdict") or "uncertain").lower(),
        "windows": int((data.get("audio") or {}).get("usable_windows") or 0),
        "ms": round(float(data.get("total_elapsed_ms") or 0), 1),
    }


def call(url: str, key: str, pcm: np.ndarray, timeout: float = 30.0) -> tuple[dict, dict]:
    body = json.dumps({"audio": base64.b64encode(wav_bytes(pcm, SR)).decode("ascii")}).encode()
    req = urllib.request.Request(url + "/api/v1/detect/voice", data=body, method="POST",
                                headers={"Content-Type": "application/json"})
    if key:
        req.add_header("X-API-Key", key)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = json.loads(resp.read().decode("utf-8", "replace"))
    return raw, parse(raw)


def pct(vals: list[float], q: float) -> float | None:
    if not vals:
        return None
    return round(float(np.percentile(vals, q)), 4)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:20091")
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--reps", type=int, default=3, help="稳定性：每个时长重复几次")
    args = ap.parse_args()

    key = api_key()
    n_slice = 5 if args.quick else 12
    ai, hu = load16(AI_WAV), load16(HU_WAV)
    print(f"[src] AI={len(ai)/SR:.2f}s  HUMAN={len(hu)/SR:.2f}s  key={'有' if key else '无'}"
          f"  window={MODEL_WINDOW_SAMPLES}样本/{MODEL_WINDOW_SAMPLES/SR:.2f}s", flush=True)

    rows: list[dict] = []
    raw_json: dict | None = None

    def run(src: str, x: np.ndarray, secs: list[float]) -> None:
        nonlocal raw_json
        for d in secs:
            for i in range(n_slice):
                frac = i / max(1, n_slice - 1)
                seg = cut(x, d, frac)
                arms = {
                    "raw": seg,
                    "pad": arm_pad(seg),
                    "tail": arm_tail(x, d, frac),
                }
                for name, pcm in arms.items():
                    pcm = _normalize_gain(pcm)
                    t0 = time.perf_counter()
                    try:
                        rj, r = call(args.url, key, pcm)
                        note = ""
                        if raw_json is None and src == "ai" and d >= 7.0:
                            raw_json = rj
                    except urllib.error.HTTPError as exc:
                        r = {"p": None, "verdict": "http_error", "windows": 0, "ms": 0,
                             "heavy": None, "light": None}
                        note = f"HTTP {exc.code}"
                    except Exception as exc:  # noqa: BLE001
                        r = {"p": None, "verdict": type(exc).__name__, "windows": 0, "ms": 0,
                             "heavy": None, "light": None}
                        note = str(exc)[:60]
                    rows.append({"src": src, "dur_s": d, "frac": round(frac, 3), "arm": name,
                                 "samples": len(pcm), "p": r["p"], "heavy": r["heavy"],
                                 "light": r["light"], "verdict": r["verdict"],
                                 "windows": r["windows"], "ms": r["ms"],
                                 "wall_ms": round((time.perf_counter() - t0) * 1000, 1),
                                 "note": note})
                    print(f"  {src} {d:>5.2f}s f={frac:.2f} {name:<4} p={r['p']} "
                          f"{r['verdict']:<13} win={r['windows']} {rows[-1]['wall_ms']:.0f}ms", flush=True)

    run("ai", ai, DURATIONS)
    run("human", hu, HU_DURATIONS)

    # 稳定性：同一段语音、同一截断，重复 reps 次
    stab: list[dict] = []
    for src, x, d in [("ai", ai, 1.5), ("ai", ai, 4.04), ("human", hu, 2.0)]:
        seg = _normalize_gain(arm_tail(x, d, 0.5))
        ps = []
        for _ in range(args.reps):
            try:
                _, r = call(args.url, key, seg)
                ps.append(r["p"])
            except Exception as exc:  # noqa: BLE001
                ps.append(None)
            time.sleep(0.2)
        stab.append({"src": src, "dur_s": d, "p": ps})
        print(f"  [stab] {src} {d}s → {ps}", flush=True)

    # 汇总
    summary: dict[str, dict] = {}
    for src in ("ai", "human"):
        for d in sorted({r["dur_s"] for r in rows if r["src"] == src}):
            for arm in ("raw", "pad", "tail"):
                sel = [r for r in rows if r["src"] == src and r["dur_s"] == d and r["arm"] == arm]
                ps = [r["p"] for r in sel if r["p"] is not None]
                key_s = f"{src}|{d}|{arm}"
                summary[key_s] = {
                    "n": len(sel), "n_p": len(ps),
                    "p50": pct(ps, 50), "p05": pct(ps, 5), "min": min(ps) if ps else None,
                    "max": max(ps) if ps else None,
                    "ge_080": sum(1 for v in ps if v >= 0.80),
                    "ge_095": sum(1 for v in ps if v >= 0.95),
                    "win_med": int(np.median([r["windows"] for r in sel])) if sel else 0,
                    "verdicts": sorted({r["verdict"] for r in sel}),
                }

    OUT.mkdir(parents=True, exist_ok=True)
    csv_path = OUT / "audio-sentence-scan.csv"
    cols = ["src", "dur_s", "frac", "arm", "samples", "p", "heavy", "light", "verdict",
            "windows", "ms", "wall_ms", "note"]
    with csv_path.open("w", encoding="utf-8-sig", newline="") as fh:
        fh.write(",".join(cols) + "\n")
        for r in rows:
            fh.write(",".join("" if r[c] is None else str(r[c]) for c in cols) + "\n")
    (OUT / "audio-sentence-scan.json").write_text(
        json.dumps({"summary": summary, "stability": stab, "rows": len(rows)},
                   ensure_ascii=False, indent=2), encoding="utf-8")
    if raw_json:
        (OUT / "audio-raw-json-7s.json").write_text(
            json.dumps(raw_json, ensure_ascii=False, indent=2)[:60000], encoding="utf-8")

    print("\n===== 汇总（p50 / p05 / min / ≥0.80 / 窗口）=====", flush=True)
    for k, v in summary.items():
        print(f"{k:<22} n={v['n_p']:>2} p50={v['p50']} p05={v['p05']} min={v['min']} "
              f"max={v['max']} ≥0.80:{v['ge_080']} win={v['win_med']}", flush=True)
    print(f"\n[out] {csv_path} / audio-sentence-scan.json", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
