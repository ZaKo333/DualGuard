"""量上游单次推理耗时是否随并发（队列长度）线性上升 —— 回答 2号 16:15 的 BUG-6。

## 背景

采集端自报 `rtt 2775ms → 5973ms`（11 分钟涨 3 秒），怀疑上游单线程排队
（`SINGLE_UPSTREAM=1`、`RHAI_INTRA_THREADS=6`）。要证伪/证实"排队"这件事，
最直接的办法是：**对上游按不同并发压同一个请求，看每次调用的耗时怎么变**。

- 如果上游真串行：k 路并发时，单次耗时 ≈ k × 单路耗时，吞吐不变；
- 如果上游能并行：k 路时单次耗时基本不变，吞吐 ≈ k 倍；
- 如果介于两者之间（有多个 worker 但队列共享），耗时会跳台阶。

## 做法

对两条上游端点各压三轮（k = 1 / 2 / 4 路，每路 R 次顺序调用）：

| 端点 | 端口 | 请求体 | 说明 |
|---|---|---|---|
| `POST /api/v1/detect/cascade` | 20091 | `{"frames":[8 张 b64 JPEG],"mode":"cascade"}` | 与 `server/core/recheck.py` 同口径（8 帧一批） |
| `POST /api/v1/detect/voice` | 20092 | `{"audio": b64(WAV 4.04s)}` | 与 `server/core/audio_recheck.py` 同口径 |

输出每档的 p50 / p90 / 吞吐 / 相对 k=1 的倍数，写 `结果\\验收\\upstream-queue.json`。

## 注意

- **只读调用**：不重启、不 kill（端口归 2号）；压测总量很小（cascade 约 8 次/档）；
- key 从 `素材与源码\\secrets.bat` 读 `SHENYING_RECHECK_KEY`，不从命令行传；
- 想跳过音频：`--no-voice`。

用法：
    python tools\\probe_upstream_queue.py
    python tools\\probe_upstream_queue.py --levels 1 2 4 8 --reps 3
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import statistics as st
import threading
import time
import urllib.request
from pathlib import Path

import cv2
import numpy as np

SRC = Path(__file__).resolve().parents[1]
WS = SRC.parent
OUT = WS / "鉴真基线测试" / "结果" / "验收"
PATCH_DIR = WS / "_对话与产物" / "模型" / "real300" / "224"
L0_DIR = WS / "鉴真基线测试" / "视频" / "v2" / "L0"
SR = 16000
WIN = 64600          # tropa 写死的 4.04s


def read_key() -> str:
    p = SRC / "secrets.bat"
    if not p.is_file():
        return ""
    txt = p.read_text(encoding="utf-8", errors="replace")
    m = re.search(r'SHENYING_RECHECK_KEY\s*=\s*"?([^"\r\n]+)"?', txt)
    return (m.group(1).strip() if m else "")


def jpeg(bgr: np.ndarray, q: int = 90) -> bytes:
    ok, buf = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), q])
    if not ok:
        raise RuntimeError("JPEG 编码失败")
    return buf.tobytes()


def load_frames(n: int = 8) -> list[bytes]:
    out = []
    for p in sorted(PATCH_DIR.glob("*.png"))[:n]:
        img = cv2.imdecode(np.fromfile(str(p), dtype=np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            continue
        out.append(jpeg(img))
    if len(out) < n:                      # 不够就直接把第一张复制满
        out = (out * n)[:n]
    return out


def load_audio() -> bytes:
    sys_audio = SRC / "server" / "core" / "audio_recheck.py"
    clip = sorted(L0_DIR.glob("*.mp4"))
    if not clip:
        raise RuntimeError("没有 L0 素材")
    cap = cv2.VideoCapture(str(clip[0]))
    cap.release()
    # 用 ffmpeg 太重；这里有现成的 read_wav？没有就直接从 B 组 wav 取一段
    wavs = sorted(WS.glob("鉴真基线测试/视频/B/**/*.wav")) if (WS / "鉴真基线测试/视频/B").is_dir() else []
    if wavs:
        import wave
        with wave.open(str(wavs[0]), "rb") as w:
            n = min(WIN, w.getnframes())
            pcm = np.frombuffer(w.readframes(n), dtype="<i2")
            sr = w.getframerate()
        buf = __import__("io").BytesIO()
        with wave.open(buf, "wb") as w2:
            w2.setnchannels(1)
            w2.setsampwidth(2)
            w2.setframerate(sr)
            w2.writeframes(pcm.astype("<i2").tobytes())
        return buf.getvalue()
    raise RuntimeError(f"没找到音频素材（{sys_audio} 需要 B 组 wav）")


def post(url: str, body: dict, key: str, timeout: float = 30.0) -> tuple[float, dict | None, str]:
    data = json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Content-Type": "application/json", "X-API-Key": key})
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
        ms = (time.perf_counter() - t0) * 1000
        try:
            return ms, json.loads(raw), ""
        except Exception:
            return ms, None, "返回不是 JSON"
    except Exception as exc:  # noqa: BLE001
        return (time.perf_counter() - t0) * 1000, None, f"{type(exc).__name__}: {exc}"


def bench(name: str, url: str, body: dict, key: str, levels, reps: int) -> list[dict]:
    rows = []
    for k in levels:
        lat: list[float] = []
        errs: list[str] = []
        lock = threading.Lock()

        def worker() -> None:
            for _ in range(reps):
                ms, obj, err = post(url, body, key)
                with lock:
                    lat.append(ms)
                    if err:
                        errs.append(err)
                    elif obj is not None and obj.get("code") not in (0, None):
                        errs.append(f"code={obj.get('code')} {obj.get('msg')}")

        ths = [threading.Thread(target=worker) for _ in range(k)]
        t0 = time.perf_counter()
        for t in ths:
            t.start()
        for t in ths:
            t.join()
        wall = time.perf_counter() - t0
        calls = len(lat)
        row = dict(endpoint=name, level=k, calls=calls,
                   p50_ms=round(st.median(lat), 1) if lat else None,
                   p90_ms=round(sorted(lat)[max(0, int(len(lat) * 0.9) - 1)], 1) if lat else None,
                   min_ms=round(min(lat), 1) if lat else None,
                   max_ms=round(max(lat), 1) if lat else None,
                   throughput_cps=round(calls / wall, 2) if wall > 0 else None,
                   errors=sorted(set(errs))[:3])
        rows.append(row)
        print(f"  {name:<10} k={k}  调用 {calls} 次  单次 p50 {row['p50_ms']}ms  "
              f"p90 {row['p90_ms']}ms  吞吐 {row['throughput_cps']} 次/秒"
              + (f"  错误 {row['errors']}" if row["errors"] else ""), flush=True)
    base = next((r["p50_ms"] for r in rows if r["level"] == 1 and r["p50_ms"]), None)
    for r in rows:
        r["vs_k1"] = round(r["p50_ms"] / base, 2) if (base and r["p50_ms"]) else None
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--levels", type=int, nargs="+", default=[1, 2, 4])
    ap.add_argument("--reps", type=int, default=2, help="每路顺序调用次数")
    ap.add_argument("--face", default="http://127.0.0.1:20091")
    ap.add_argument("--voice", default="http://127.0.0.1:20092")
    ap.add_argument("--no-voice", action="store_true")
    args = ap.parse_args()

    key = read_key()
    if not key:
        print("[ERROR] 没读到 SHENYING_RECHECK_KEY（素材与源码\\secrets.bat）")
        return 2
    frames = load_frames(8)
    print(f"人脸批：8 帧，合计 {sum(len(f) for f in frames) / 1024:.1f} KB")
    rows: list[dict] = []

    print("\n=== 1) 人脸级联 /api/v1/detect/cascade（8 帧一批，与 recheck.py 同口径）===")
    rows += bench("cascade", args.face + "/api/v1/detect/cascade",
                  {"frames": [base64.b64encode(f).decode("ascii") for f in frames],
                   "mode": "cascade"}, key, args.levels, args.reps)

    if not args.no_voice:
        try:
            wav = load_audio()
            print(f"\n=== 2) 语音 /api/v1/detect/voice（一段 4.04s WAV，{len(wav)/1024:.0f} KB）===")
            rows += bench("voice", args.voice + "/api/v1/detect/voice",
                          {"audio": base64.b64encode(wav).decode("ascii")}, key, args.levels, args.reps)
        except Exception as exc:  # noqa: BLE001
            print(f"[WARN] 音频这轮跳过：{exc}")

    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "upstream-queue.json").write_text(
        json.dumps(dict(rows=rows, levels=args.levels, reps=args.reps,
                        cpu=__import__("os").cpu_count()), ensure_ascii=False, indent=1),
        encoding="utf-8")
    print(f"\n明细 {OUT / 'upstream-queue.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
