"""诊断：同一段会议录音在不同电平下的 tropa 分数。

动机：会议回环抓到的真人语音 peak 1.0003（已削顶），两套模型都给 0.908，
但 final_verdict 仍是 human（阈值 0.96）。要分清"模型把真人当假"是电平问题
还是内容问题，就把同一段音频缩放到不同电平各测一次。
"""

from __future__ import annotations

import base64
import io
import json
import os
import urllib.request
import wave

import numpy as np

TAG = "http://127.0.0.1:20091"
KEY = os.environ.get("SHENYING_RECHECK_KEY", "")


def score(arr: np.ndarray, sr: int, tag: str) -> None:
    a16 = (np.clip(arr, -1.0, 1.0) * 32767).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as g:
        g.setnchannels(1)
        g.setsampwidth(2)
        g.setframerate(sr)
        g.writeframes(a16.tobytes())
    body = json.dumps({"audio": base64.b64encode(buf.getvalue()).decode()}).encode()
    req = urllib.request.Request(
        TAG + "/api/v1/detect/voice",
        data=body,
        headers={"Content-Type": "application/json", "X-API-Key": KEY},
    )
    data = json.load(urllib.request.urlopen(req, timeout=120))["data"]
    stages = data.get("stages", {})
    p = (stages.get("voice_heavy") or {}).get("p_fake")
    if p is None:
        p = (stages.get("voice_light") or {}).get("p_fake_max")
    print(f"{tag:<16} p_fake={p}  verdict={data.get('final_verdict')}  {str(data.get('reason'))[:44]}")


def main() -> int:
    names = [f for f in os.listdir("out/ab_live") if f.endswith(".wav")]
    path = os.path.join("out/ab_live", names[0])
    with wave.open(path, "rb") as f:
        sr = f.getframerate()
        pcm = np.frombuffer(f.readframes(f.getnframes()), dtype=np.int16)
    x = pcm.astype(np.float32) / 32768.0
    peak = float(np.max(np.abs(x)))
    clipped = int(np.sum(np.abs(pcm) >= 32000))
    print(f"{path}  sr={sr}  时长={len(x)/sr:.1f}s  peak={peak:.4f}  削顶样本={clipped} ({clipped/len(pcm)*100:.1f}%)")

    cur_db = 20 * np.log10(max(peak, 1e-9))
    for target, tag in ((-6.0, "peak -6dBFS"), (-20.0, "peak -20dBFS"), (-35.0, "peak -35dBFS")):
        score(x * 10 ** ((target - cur_db) / 20), sr, tag)
    score(np.zeros_like(x) + 1e-5, sr, "near-silence")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
