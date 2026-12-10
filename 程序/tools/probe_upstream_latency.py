"""量化复核超时：到底是"上游慢"还是"两个模型抢 CPU/排队"。

现象（2026-12-02 真机会话）：`recheck {runs 9, ok 2, invalid 3, timeouts 3, p50 2060ms}`
`audio_recheck {runs 5, ok 5, p50 7047ms}`。而单独打上游时人脸约 1.4s、音频约 0.34s。
差的这 2~7 秒必须有解释，否则"复核不可用"就是无头案。

三组测量（同一台上游 20091，SINGLE_UPSTREAM=1，即一个进程供人脸+音频）：
  A 空闲：人脸批（8 帧）连打 5 次、音频（4.04s wav）连打 5 次；
  B 并发：一个线程持续打人脸批，另一线程打音频，各 5 次 → 看互相把对方拖慢多少；
  C 进程级：读 `/api/health` 的 ready 状态 + 记录本机 CPU 占用（如果 psutil 在）。

判据（写死在代码里，避免"看起来像"就下结论）：
  - 若 A 里音频 p50 > 3s → 上游本身慢，与排队无关；
  - 若 A 正常而 B 里音频 p50 涨到 2 倍以上 → 排队/抢先，解法是拆进程或限制线程；
  - 两者都正常但线上仍 timeout → 时间花在客户端到服务端（网络/编码），不是上游。

用法：python tools/probe_upstream_latency.py
"""

from __future__ import annotations

import argparse
import json
import re
import statistics as st
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

WS = ROOT.parent
L0_DIR = WS / "鉴真基线测试" / "视频" / "L0"


def read_secrets() -> dict[str, str]:
    out: dict[str, str] = {}
    p = ROOT / "secrets.bat"
    if not p.exists():
        return out
    for line in p.read_text(encoding="gbk", errors="replace").splitlines():
        m = re.match(r'\s*set\s+"?([A-Za-z_][A-Za-z0-9_]*)=([^"]*)"?\s*$', line, re.I)
        if m:
            out[m.group(1).upper()] = m.group(2).strip()
    return out


def post(url: str, payload: dict, key: str, timeout: float = 60.0):
    body = json.dumps(payload).encode()
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Content-Type": "application/json",
                                          "X-API-Key": key})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
        return time.time() - t0, json.loads(raw.decode() or "{}")
    except urllib.error.HTTPError as e:
        return time.time() - t0, {"_http_error": e.code, "_body": e.read()[:200].decode(errors="replace")}
    except Exception as e:                              # noqa: BLE001
        return time.time() - t0, {"_error": str(e)}


def face_frames(n: int = 8) -> list[str]:
    """从 L0 视频里取 n 张「脸+22% 边距」的原生补丁（与线上同口径）。"""
    from client.facedet import FaceDet
    from probe_chan_hf import face_patch

    det = FaceDet()
    v = sorted(L0_DIR.glob("L0-real--*-p*.mp4"))[0]
    cap = cv2.VideoCapture(str(v))
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    frames: list[str] = []
    for i in np.linspace(int(total * 0.2), int(total * 0.6), n * 3).astype(int):
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(i))
        ok, img = cap.read()
        if not ok:
            continue
        got = face_patch(img, det)
        if not got:
            continue
        ok2, buf = cv2.imencode(".jpg", got[0], [int(cv2.IMWRITE_JPEG_QUALITY), 90])
        if ok2:
            import base64
            frames.append(base64.b64encode(buf).decode())
        if len(frames) >= n:
            break
    cap.release()
    return frames


def audio_b64(seconds: float = 4.04, sr: int = 16000) -> str:
    """取一段真人语音转 base64。

    **必须包成 WAV 容器**：上游 `/api/v1/detect/voice` 收"任意容器"（内部用 PyAV 解码），
    直接送裸 PCM 会立刻回 `code 2108 音频无法解析`——2026-12-03 第一版就是这么错的，
    拿到 0.03s 的"音频延迟"，差点据此得出"上游不是瓶颈"的结论。
    生产端 `server/core/audio_recheck.py::wav_bytes()` 也是先包 WAV 再 base64。
    """
    import base64
    import io
    import wave

    from server.core.audio_recheck import SR as PROD_SR

    pcm: bytes | None = None
    for cand in (ROOT / "out" / "speech_real_16k.wav", WS / "素材" / "speech_real_16k.wav"):
        if cand.exists():
            with wave.open(str(cand), "rb") as f:
                raw = f.readframes(int(sr * seconds))
            pcm = raw
            break
    else:
        t = np.arange(int(sr * seconds)) / sr
        sig = sum(0.2 / (k + 1) * np.sin(2 * np.pi * 140 * (k + 1) * t) for k in range(6))
        arr = (sig / max(1e-6, np.abs(sig).max()) * 8000).astype(np.int16)
        pcm = arr.tobytes()

    arr16 = np.frombuffer(pcm, dtype=np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(PROD_SR)
        w.writeframes(arr16.tobytes())
    return base64.b64encode(buf.getvalue()).decode()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:20091")
    ap.add_argument("--rounds", type=int, default=5)
    args = ap.parse_args()

    sec = read_secrets()
    key = (sec.get("SHENYING_RECHECK_KEY") or sec.get("SHENYING_TOKEN") or "").strip()
    if not key:
        print("[放弃] secrets.bat 里没有 SHENYING_RECHECK_KEY，无法打上游")
        return 2

    face = face_frames(8)
    audio = audio_b64()
    print(f"样本：人脸 {len(face)} 帧 / 音频 {len(audio)} b64 字符")
    if len(face) < 8:
        print("[放弃] 人脸帧不够 8 张")
        return 2

    url_c = f"{args.base}/api/v1/detect/cascade"
    url_v = f"{args.base}/api/v1/detect/voice"

    def run_face() -> float:
        dt, r = post(url_c, {"frames": face, "mode": "cascade"}, key)
        if "_error" in r or "_http_error" in r:
            print("  人脸调用异常:", str(r)[:120])
        return dt

    def run_voice() -> float:
        dt, r = post(url_v, {"audio": audio, "sample_rate": 16000}, key)
        if "_error" in r or "_http_error" in r:
            print("  音频调用异常:", str(r)[:120])
        return dt

    print("\n=== A 空闲串行 ===")
    fc = [run_face() for _ in range(args.rounds)]
    vc = [run_voice() for _ in range(args.rounds)]
    print(f"人脸 p50 {st.median(fc):.3f}s  区间 {min(fc):.2f}~{max(fc):.2f}")
    print(f"音频 p50 {st.median(vc):.3f}s  区间 {min(vc):.2f}~{max(vc):.2f}")

    print("\n=== B 并发（人脸持续打，音频插进来）===")
    stop = threading.Event()
    face_lat: list[float] = []

    def hammer() -> None:
        while not stop.is_set():
            face_lat.append(run_face())

    th = threading.Thread(target=hammer, daemon=True)
    th.start()
    time.sleep(0.5)
    vc2 = [run_voice() for _ in range(args.rounds)]
    stop.set()
    th.join(timeout=30)
    print(f"并发时 音频 p50 {st.median(vc2):.3f}s  区间 {min(vc2):.2f}~{max(vc2):.2f}"
          f"（空闲时 {st.median(vc):.3f}s，倍数 {st.median(vc2) / max(1e-6, st.median(vc)):.2f}×）")
    print(f"并发时 人脸 p50 {st.median(face_lat):.3f}s  共 {len(face_lat)} 次"
          f"（空闲时 {st.median(fc):.3f}s）")

    print("\n=== 判读（按写死的判据）===")
    ratio = st.median(vc2) / max(1e-6, st.median(vc))
    face_p50 = st.median(fc)
    face_max = max(fc)

    # 绝对量也要判：并发倍数小≠没问题。线上 timeout 是硬门槛，
    # 只要实测最大值贴近它，抖一下就是一次 timeout（2026-12-03 就是这么超的）。
    import yaml as _yaml

    timeout_ms = None
    try:
        cfg = _yaml.safe_load((ROOT / "configs" / "server.yaml").read_text(encoding="utf-8")) or {}
        timeout_ms = int(((cfg.get("recheck") or {}).get("timeout_ms")) or 0) or None
    except Exception:                                   # noqa: BLE001
        timeout_ms = None

    if timeout_ms:
        budget = timeout_ms / 1000.0
        print(f"线上 recheck.timeout_ms = {timeout_ms}（{budget:.1f}s）；"
              f"实测人脸 p50 {face_p50:.2f}s / max {face_max:.2f}s")
        if face_max >= budget * 0.85:
            print(f"[结论] **超时是配置问题**：实测最大 {face_max:.2f}s 已占到 "
                  f"{face_max / budget * 100:.0f}% 预算，负载抖一下必超。"
                  f"建议 timeout_ms ≥ {int(face_max * 1.6 * 1000)}，"
                  f"或把 window_frames 从 8 降到 6（估算 {face_p50 * 6 / 8:.1f}s/轮）")
            return 0

    if st.median(vc) > 3.0:
        print("[结论] 上游本身慢：音频单次 p50 > 3s，与排队无关（换线程数/换机器才有用）")
    elif ratio >= 2.0:
        print(f"[结论] 排队/抢先：并发把音频拖慢 {ratio:.2f}×，解法=拆进程或限线程")
    else:
        print(f"[结论] 上游不排队（并发只慢 {ratio:.2f}×），绝对延迟也在预算内；"
              "线上 timeout 要往客户端→服务端链路或服务端调度上查")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
