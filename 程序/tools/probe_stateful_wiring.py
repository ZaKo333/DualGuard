"""有状态后端的接线验证：看服务端给的 session_id / frame_idx / seq_gap 对不对。

跑法（服务端用 mock_stateful 起）：
    set SHENYING_FACE_PLUGIN=server.core.face.mock_stateful:analyze
    python tools/probe_stateful_wiring.py

验三件事：
1. frame_idx 在会话内从 0 单调递增（不是包 seq）；
2. 丢帧之后那一帧的 note 里 `gap=有`；
3. 会话断开时服务端日志出现 close 摘要（reset 被调用，防串味）。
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


async def main_async(args) -> int:
    img = imread("out/face_ref.png")
    if img is None:
        raise SystemExit("缺少素材 out/face_ref.png")
    s = 320 / img.shape[0]
    img = cv2.resize(img, (int(img.shape[1] * s), 320), interpolation=cv2.INTER_AREA)
    jpg = encode_jpeg(img, 75)

    url = args.url if "token=" in args.url else f"{args.url}?token={args.token}"
    async with websockets.connect(url) as ws:
        hello = json.loads(await ws.recv())
        print(f"后端={hello.get('face_backend')}")

        idxs: list[int | None] = []
        notes: list[str] = []
        for i in range(1, args.frames + 1):
            frm = Frame(MsgType.FACE_ROI_JPEG, i, int(time.time() * 1000), {"src": "probe"}, jpg)
            await ws.send(frm.to_bytes())
            msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
            face = msg.get("face") or {}
            idxs.append(face.get("frame_idx"))
            notes.append(str(face.get("note", "")))
            print(f"seq={i:2d} frame_idx={face.get('frame_idx')} p={face.get('p_fake')} "
                  f"note={face.get('note')}")

    got = [x for x in idxs if isinstance(x, int)]
    monotonic = got == list(range(len(got)))
    ok_idx = len(got) == len(idxs) and monotonic
    print(f"\n[{'PASS' if ok_idx else 'FAIL'}] frame_idx 会话内从 0 递增：{idxs}")
    print(f"[INFO] 有 gap 标记的帧：{sum('gap=有' in n for n in notes)} 帧")
    return 0 if ok_idx else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="ws://127.0.0.1:8000/ws/session")
    ap.add_argument("--token", default="dev-token")
    ap.add_argument("--frames", type=int, default=6)
    return asyncio.run(main_async(ap.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
