"""端到端验证"画面静止 → 非实时"这条判决轴（走真实 WebSocket）。

做法：连 `/ws/session`，连发几帧同一张 JPEG，帧 meta 里带 `static_s`：
- 第一段 `static_s=0.4`：应当判实时（live=live），不告警；
- 第二段 `static_s=3.6`：应当判非实时（live=static），level=high，且**只告警一次**。

之所以要这个脚本而不只跑单测：`static_s` 是客户端在编码线程里量出来的，
要确认它真的经过帧 meta → 服务端 session → fusion 这条路，而不是只在单测里成立。

跑法（服务端用 off 后端即可，不需要模型）：
    python tools\\probe_static_ws.py --url ws://127.0.0.1:8000/ws/session --token dev-token
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from shared.imgio import imread  # noqa: E402
from shared.protocol import MsgType, Frame  # noqa: E402

FAILED: list[str] = []


def check(ok: bool, name: str, detail: str = "") -> None:
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""))
    if not ok:
        FAILED.append(name)


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="ws://127.0.0.1:8000/ws/session")
    ap.add_argument("--token", default="dev-token")
    ap.add_argument("--image", default=str(ROOT / "out" / "face_ref.png"))
    args = ap.parse_args()

    import cv2
    import websockets

    img = imread(args.image)
    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
    if not ok:
        print("编码失败")
        return 2
    jpeg = buf.tobytes()

    url = args.url if "token=" in args.url else f"{args.url}?token={args.token}"
    async with websockets.connect(url, max_size=None) as ws:
        hello = json.loads(await ws.recv())
        print(f"hello face={hello.get('face_backend')} audio={hello.get('audio_recheck_backend')}")

        async def send(static_s: float, n: int, seq0: int) -> list[dict]:
            got = []
            for i in range(n):
                seq = seq0 + i
                fr = Frame(
                    mtype=MsgType.FACE_ROI_JPEG,
                    seq=seq,
                    t_ms=int(1000 + seq),
                    meta={"static_s": static_s, "face_px": 220, "w": img.shape[1], "h": img.shape[0]},
                    payload=jpeg,
                )
                await ws.send(fr.to_bytes())
                while True:
                    obj = json.loads(await ws.recv())
                    if obj.get("type") == "frame" or "fused" in obj:
                        if obj.get("seq") == seq:
                            got.append(obj.get("fused") or {})
                            break
            return got

        live_frames = await send(0.4, 4, 1)
        last_live = live_frames[-1]
        # 没有模型分、又没到静止阈值时，服务端什么都不该断言（live 缺省）
        check(last_live.get("live") in (None, "live"), "静止 0.4s 不产生非实时判决",
              f"live={last_live.get('live')} level={last_live.get('level')}")
        check(last_live.get("level") != "high", "实时时不因静止被拉成高危",
              f"level={last_live.get('level')}")

        static_frames = await send(3.6, 6, 100)
        first = static_frames[0]
        check(first.get("live") == "static", "静止 3.6s 判为非实时",
              f"live={first.get('live')} note={first.get('note')}")
        check(first.get("level") == "high", "非实时按高危处理", f"level={first.get('level')}")
        gated = [f for f in static_frames if f.get("state") == "gated"]
        check(len(gated) == 1, "静止持续期间只告警一次（边沿触发）",
              f"gated={len(gated)}/{len(static_frames)}")
        check(any("静止" in (f.get("live_note") or "") for f in static_frames),
              "回包里带可读原因", str(static_frames[0].get("live_note")))

    print(f"\n{'全部通过' if not FAILED else str(len(FAILED)) + ' 项失败'}")
    return 0 if not FAILED else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
