"""退化感知的端到端验证：走真实 WebSocket 协议，看服务端下发的 quality / degraded。

跑法（先起服务端，且人脸后端建议用 mock）：
    python tools/probe_degradation_e2e.py --url ws://127.0.0.1:8000/ws/session --token dev-token

做三件事：
1. 发一张清晰人脸 → 期望 quality.grade=0，fused 里没有 degraded；
2. 发同一张但磨皮 c=3% → 期望 quality.grade>=1，fused 带 degraded；
3. 发重高斯降噪版本 → 期望 quality.grade=2。

用模拟"同一路摄像头"的方式发帧（同 session、连续 seq），顺便验证有状态会话下
退化判定不会互相污染。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cv2  # noqa: E402
import websockets  # noqa: E402

from shared.imgio import encode_jpeg, imread  # noqa: E402
from shared.protocol import Frame, MsgType  # noqa: E402
from tools.calibrate_degradation import beauty  # noqa: E402


def load_face(height: int = 320):
    img = imread("out/face_ref.png")
    if img is None:
        raise SystemExit("缺少素材 out/face_ref.png")
    s = height / img.shape[0]
    return cv2.resize(img, (int(img.shape[1] * s), height), interpolation=cv2.INTER_AREA)


async def ask(ws, seq: int, img, quality: int = 75) -> dict:
    jpg = encode_jpeg(img, quality)
    frm = Frame(MsgType.FACE_ROI_JPEG, seq, int(time.time() * 1000), {"src": "probe_degradation"}, jpg)
    await ws.send(frm.to_bytes())
    while True:
        msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
        if msg.get("seq") == seq and msg.get("face") is not None:
            return msg


async def main_async(args) -> int:
    face = load_face()
    cases = [
        ("清晰", face, lambda m: m["face"].get("quality", {}).get("grade") == 0
         and "degraded" not in (m.get("fused") or {})),
        ("磨皮 c=3%", beauty(face, 0.03), lambda m: m["face"].get("quality", {}).get("grade", 0) >= 1
         and "degraded" in (m.get("fused") or {})),
        ("重降噪", cv2.GaussianBlur(face, (0, 0), 2.5),
         lambda m: m["face"].get("quality", {}).get("grade") == 2
         and "degraded" in (m.get("fused") or {})),
    ]

    ok = 0
    url = args.url if "token=" in args.url else f"{args.url}?token={args.token}"
    async with websockets.connect(url) as ws:
        hello = json.loads(await ws.recv())
        print(f"服务端：protocol={hello.get('protocol')} 人脸后端={hello.get('face_backend')} "
              f"可用={hello.get('face_available')} demo={hello.get('demo')}")
        await ws.send(Frame(MsgType.CONFIG, 0, int(time.time() * 1000),
                            {"fps": 4, "roi": None, "src": "probe"}, b"").to_bytes())
        for i, (name, img, pred) in enumerate(cases, start=1):
            msg = await ask(ws, i, img)
            q = msg["face"].get("quality") or {}
            fused = msg.get("fused") or {}
            good = bool(pred(msg))
            ok += int(good)
            print(("PASS " if good else "FAIL ") + f"{name}: quality={q.get('grade')} "
                  f"({q.get('name')}) p_fake={msg['face'].get('p_fake')} "
                  f"fused.ema={fused.get('ema')} degraded={fused.get('degraded')}")
    print(f"\n{ok}/{len(cases)} PASS")
    return 0 if ok == len(cases) else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="ws://127.0.0.1:8000/ws/session")
    ap.add_argument("--token", default="dev-token")
    args = ap.parse_args()
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    raise SystemExit(main())
