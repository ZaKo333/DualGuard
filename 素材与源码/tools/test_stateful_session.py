"""会话层的有状态接线回归（不需要网络/声卡/磁盘）。

验四件事：
1. 人帧的 `frame_idx` 从 0 递增，且随回包下发；
2. 上一帧被"实时策略"丢掉时，下一帧的 meta 与回包都带 `seq_gap`；
3. 会话结束时调用后端的 `reset(session_id)`；
4. `frame_idx` 的 `_face_idx` 契约（m04162 一直缺的那条）：
   - 模型抛异常也要推进，**绝不复用**同一个 idx（自增在 `finally` 里，
     12-03 那次状态化模型 key 冲突就是因为它曾写在成功路径上）；
   - 新会话从 0 重新开始（idx 是会话私有的，不是进程级计数器）；
   - 纯音频帧不消耗 idx（它没交给人脸模型，不该在模型那边占号）。

慢模型用 sleep 模拟：判 120ms，而两帧几乎同时到达，第二帧必然撞上 `_face_busy`。
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# 契约测试不关心生成轴（它不是本用例的被测对象），关掉能省每个会话建 ONNX 的 1~2 秒；
# 必须在 import server.core.session 之前设，Session.__init__ 里读它。
os.environ["SHENYING_GENERATED_AXIS"] = "off"

import numpy as np  # noqa: E402

from server.core.face import ContractError  # noqa: E402
from server.core.face.base import FaceAnalyzer, FaceResult  # noqa: E402
from server.core.fusion import FusionConfig  # noqa: E402
from server.core.session import Session  # noqa: E402
from shared.imgio import encode_jpeg, imread  # noqa: E402
from shared.protocol import Frame, MsgType  # noqa: E402

ROWS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    ROWS.append((name, ok, detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name + (f"  —— {detail}" if detail else ""))


class SlowStateful(FaceAnalyzer):
    STATEFUL = True

    def __init__(self, sleep_s: float = 0.12):
        self.name = "slow-stateful"
        self.available = True
        self.reason = ""
        self.sleep_s = sleep_s
        self.metas: list[dict] = []
        self.resets: list[str | None] = []

    def analyze(self, frame_bgr, meta: dict):
        self.metas.append(dict(meta))
        time.sleep(self.sleep_s)
        return FaceResult(p_fake=0.7, conf=0.5, backend=self.name)

    def reset(self, session_id: str | None = None) -> None:
        self.resets.append(session_id)


def make_jpeg() -> bytes:
    img = imread("out/face_ref.png")
    if img is None:
        img = np.full((240, 160, 3), 128, np.uint8)
    return encode_jpeg(img, 75)


async def main_async() -> int:
    jpg = make_jpeg()
    an = SlowStateful()
    ses = Session("sess-test", chain=_Chain(an), fc=FusionConfig())

    print("== 1. frame_idx 递增 ==")
    for i in (1, 2, 3):
        await ses.handle(Frame(MsgType.FACE_ROI_JPEG, i, 0, {}, jpg))
    idxs = [m.get("frame_idx") for m in an.metas]
    check("frame_idx 从 0 递增", idxs == list(range(len(idxs))), str(idxs))
    check("meta 带 session_id", all(m.get("session_id") == "sess-test" for m in an.metas),
          str([m.get("session_id") for m in an.metas]))

    print("== 2. 丢帧要留 gap 标记 ==")
    an.metas.clear()
    t0 = time.perf_counter()
    r1, r2 = await asyncio.gather(
        ses.handle(Frame(MsgType.FACE_ROI_JPEG, 10, 0, {}, jpg)),
        ses.handle(Frame(MsgType.FACE_ROI_JPEG, 11, 0, {}, jpg)),
    )
    msgs = [json.loads(r1), json.loads(r2)]
    dropped = [m for m in msgs if (m.get("face") or {}).get("seq_gap")]
    check("并发第二帧被标记丢弃", len(dropped) == 1,
          f"{len(dropped)} 帧带 seq_gap，耗时 {(time.perf_counter() - t0) * 1000:.0f}ms")

    await ses.handle(Frame(MsgType.FACE_ROI_JPEG, 12, 0, {}, jpg))
    last_meta = an.metas[-1] if an.metas else {}
    check("丢帧后的下一帧 meta 带 seq_gap", bool(last_meta.get("seq_gap")), str(last_meta))

    print("== 3. 关闭时 reset ==")
    ses.close()
    check("reset(session_id) 被调用", an.resets == ["sess-test"], str(an.resets))

    # ---- 4. `_face_idx` 契约（m04162） ----------------------------------
    print("== 4. frame_idx 契约（异常不复用 / 会话私有 / 音频不占号） ==")

    class FlakyStateful(SlowStateful):
        """第 2 次调用抛契约错误，模拟状态化模型"这一帧我收下了但不认"。"""

        def __init__(self) -> None:
            super().__init__(sleep_s=0.0)

        def analyze(self, frame_bgr, meta: dict):
            self.metas.append(dict(meta))
            if len(self.metas) == 2:
                raise ContractError("模拟模型异常")
            return FaceResult(p_fake=0.7, conf=0.5, backend=self.name)

    an2 = FlakyStateful()
    ses2 = Session("sess-flaky", chain=_Chain(an2), fc=FusionConfig())
    for i in (1, 2, 3, 4):
        await ses2.handle(Frame(MsgType.FACE_ROI_JPEG, i, 0, {}, jpg))
    idxs2 = [m.get("frame_idx") for m in an2.metas]
    check("异常后 idx 不复用（[0,1,2,3]）", idxs2 == [0, 1, 2, 3], str(idxs2))
    check("异常被记成 contract_errors", ses2.stats.contract_errors == 1,
          f"contract_errors={ses2.stats.contract_errors}")
    check("异常后仍在判（4 帧都进了模型）", len(an2.metas) == 4, f"{len(an2.metas)} 次 analyze")

    an3 = SlowStateful(sleep_s=0.0)
    ses3 = Session("sess-second", chain=_Chain(an3), fc=FusionConfig())
    # 先喂一帧纯音频：它没交给人脸模型，不该占号；接着那一帧人脸必须是 0。
    # 这一条同时覆盖「新会话从 0 开始」与「音频不消耗 idx」两个性质，
    # 合成一个 Session 是为了省一次 ONNX 装载（每次约 1.5s）。
    await ses3.handle(Frame(MsgType.AUDIO_PCM16, 1, 0, {"sr": 16000},
                            b"\x00\x00" * 1600))
    await ses3.handle(Frame(MsgType.FACE_ROI_JPEG, 2, 0, {}, jpg))
    idxs3 = [m.get("frame_idx") for m in an3.metas]
    check("新会话 idx 从 0 开始（会话私有）", idxs3 == [0], str(idxs3))
    check("纯音频帧不消耗 frame_idx（先音频后人脸仍是 0）", idxs3 == [0], str(idxs3))
    ses3.close()
    ses2.close()

    fails = [r for r in ROWS if not r[1]]
    print(f"\n== 结论：{len(ROWS) - len(fails)}/{len(ROWS)} 通过 ==")
    return 0 if not fails else 1


class _Chain:
    """最小 FaceChain 替身：Session 只用到 .available 与 .analyzer。"""

    def __init__(self, analyzer: FaceAnalyzer):
        self.analyzer = analyzer
        self.attempts: list = []

    @property
    def available(self) -> bool:
        return True

    def info(self) -> dict:
        return {"backend": self.analyzer.name, "available": True, "reason": "", "attempts": []}


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main_async()))
