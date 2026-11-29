"""活体一次性准入闸的端到端探针（走我们自己的 WS，不是直连 10090）。

用一张照片充当"镜头前的人"：三段动作都做不出来，正确结果是被判失败，
且**鉴伪链路不中断**——这正是"失败只标记不阻断"要证明的东西。

    python tools\\probe_liveness_ws.py --frames 10

前提：服务端 8000 已起且 liveness backend=remote（指向 10090）。
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from shared.protocol import AUDIO_SR, MsgType, Frame  # noqa: E402


def _frames_b64(path: Path, n: int) -> list[str]:
    """把一张图重复成 n 帧。照片不会动，正好用来证明"静止画面过不了活体"。"""
    data = base64.b64encode(path.read_bytes()).decode("ascii")
    return [data] * n


async def _run(url: str, token: str, frames: list[str], seconds: float) -> int:
    import websockets

    full = f"{url}?token={token}" if token and "token=" not in url else url
    async with websockets.connect(full, max_size=32 * 1024 * 1024) as ws:
        hello = json.loads(await ws.recv())
        print(f"hello: 后端={hello.get('face_backend')} 活体={hello.get('liveness_backend')} "
              f"可用={hello.get('liveness_available')}")
        if not hello.get("liveness_available"):
            print("[FAIL] 服务端没有可用的活体后端，先起 10090 或设 SHENYING_LIVENESS_KEY")
            return 1

        await ws.send(Frame(mtype=MsgType.LIVENESS, seq=1, t_ms=int(time.time() * 1000),
                            meta={"op": "start"}, payload=b"").to_bytes())
        reply = json.loads(await asyncio.wait_for(ws.recv(), timeout=15))
        print(f"start → status={reply.get('status')} actions={reply.get('actions')} "
              f"challenge={str(reply.get('challenge_id'))[:12]}…")
        actions = reply.get("actions") or []
        if not actions:
            print(f"[FAIL] 没拿到动作序列：{reply.get('reason') or reply.get('error')}")
            return 1

        final = None
        for idx, action in enumerate(actions):
            body = json.dumps({"frames": frames}).encode("utf-8")
            await ws.send(Frame(mtype=MsgType.LIVENESS, seq=2 + idx, t_ms=int(time.time() * 1000),
                                meta={"op": "segment", "index": idx, "action": action},
                                payload=body).to_bytes())
            reply = json.loads(await asyncio.wait_for(ws.recv(), timeout=30))
            print(f"  段{idx} {action:10s} status={reply.get('status'):8s} "
                  f"next={reply.get('status')} reason={reply.get('reason') or reply.get('error') or '-'}")
            if reply.get("status") in ("passed", "failed"):
                final = reply
                break

        if final is None:
            print("[WARN] 三段都提交了但没收到终局结论（服务端可能仍在等更多帧）")
        else:
            ok = final.get("status") == "failed" and final.get("passed") is False
            print(f"终局：status={final.get('status')} passed={final.get('passed')} "
                  f"reason={final.get('reason') or '-'}")
            print("[PASS] 照片被判失败" if ok else "[FAIL] 照片没有被判失败——准入闸有漏洞")

        # 关键：活体失败后鉴伪必须还能跑
        img = frames[0]
        raw = base64.b64decode(img)
        sent = 0
        votes = []
        t_end = time.time() + seconds
        while time.time() < t_end:
            await ws.send(Frame(mtype=MsgType.FACE_ROI_JPEG, seq=100 + sent,
                                t_ms=int(time.time() * 1000),
                                meta={"q": 1, "w": 160, "h": 160, "face_px": 120},
                                payload=raw).to_bytes())
            sent += 1
            try:
                obj = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
            except asyncio.TimeoutError:
                continue
            fused = obj.get("fused") or {}
            if fused.get("votes") is not None:
                votes.append((fused.get("votes"), fused.get("rounds"), fused.get("state")))
            await asyncio.sleep(0.1)
        print(f"活体失败后仍发送 {sent} 帧给人脸通道")
        if votes:
            print(f"融合投票：首票={votes[0]} 末票={votes[-1]} 共 {len(votes)} 次回包带 votes")
            grew = votes[-1][0] > votes[0][0] or votes[-1][0] >= 1
            print("[PASS] 鉴伪链路未中断，投票按轮次推进" if grew
                  else "[WARN] votes 没有推进，检查复核器是否在出结论")
        else:
            print("[WARN] 回包里没有 votes 字段，确认服务端是轮次去重版本")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="ws://127.0.0.1:8000/ws/session")
    ap.add_argument("--token", default="dev-token")
    ap.add_argument("--image", default=str(ROOT / "out" / "face_ref.png"))
    ap.add_argument("--frames", type=int, default=10, help="每段上传多少帧（上游要 >=8）")
    ap.add_argument("--seconds", type=float, default=8.0, help="活体结束后继续发人脸的时长")
    args = ap.parse_args()

    img = Path(args.image)
    if not img.exists():
        print(f"[FAIL] 找不到素材 {img}")
        return 2
    frames = _frames_b64(img, args.frames)
    return asyncio.run(_run(args.url, args.token, frames, args.seconds))


if __name__ == "__main__":
    raise SystemExit(main())
