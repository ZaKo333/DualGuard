"""回归：静音时不要把旧音频的结论留在界面上 + 退化估计的尺寸口径。

两个都是 2026-11-30 真实会议里踩出来的：
1. 会议静音（客户端按门控停发 PCM）时，`AudioRechecker` 缓冲区里还留着几十秒前的
   说话声，于是每 6 秒拿同一段旧音频重算一次，界面出现 `-240 dBFS · p=0.990`
   （并带进融合，把真人报成"可疑"）。修法：输入断流超过 `hold_s` 就作废。
2. `_face_region` 一度把人脸框抠出来只量脸皮，但 `_SIZE_BANDS` 是按 ROI 口径标定的，
   读数整体偏低 → 真人被判"重度平滑" → 界面"证据不足"。修法：量上传的整块补丁，
   尺寸仍用 `meta.face_px`（真实人脸短边），而不是补丁短边/框内短边。

跑：python tools/test_stale_input.py
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402

from server.core.audio_recheck import AudioRechecker  # noqa: E402
from server.core.session import Session  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, cond: bool, extra: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok   {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name} {extra}")


class _StubBackend:
    name = "stub"
    available = True
    reason = ""


def _tone(seconds: float = 3.6, sr: int = 16000, amp: float = 0.2) -> bytes:
    t = np.arange(int(sr * seconds), dtype=np.float32) / sr
    x = (amp * np.sin(2 * np.pi * 220 * t) * 32767).astype("<i2")
    return x.tobytes()


def test_audio_hold() -> None:
    print("[1] 输入断流后作废音频结论")
    r = AudioRechecker(_StubBackend(), hold_s=5.0)  # type: ignore[arg-type]
    r.feed(_tone())                                  # 4 秒内的语音，足够起一轮
    check("刚收到音频时不算断流", not r._stale_input())  # noqa: SLF001
    # 伪造一条"刚算出来"的结论
    r._latest = {"p_fake": 0.99, "at": time.time(), "round_id": 1}  # noqa: SLF001
    check("新鲜结论可用", r.p_now() == 0.99)

    r._last_recv = time.time() - 6.0                 # noqa: SLF001
    check("断流 6s（> hold_s）后 p_now 返回 None", r.p_now() is None)
    check("断流后不再触发新一轮", r.maybe_start() is False)


def test_face_region_scale() -> None:
    print("[2] 退化估计的尺寸口径")
    img = np.full((324, 324, 3), 128, np.uint8)      # 人脸 208px + 22% 边距 ≈ 324
    region = Session._face_region(img, {"face_px": 208, "face_box": [58, 58, 208, 208]})
    check("有 face_px 时返回整块补丁", region is not None and region[0] is img)
    check("尺寸取真实人脸 208 而不是补丁 324", region is not None and region[1] == 208,
          f"got={None if region is None else region[1]}")

    check("人脸 <90px 时返回 None（判定不可靠）",
          Session._face_region(img, {"face_px": 80}) is None)

    region = Session._face_region(img, {})
    check("没带 face_px 时退回图像短边", region is not None and region[1] == 324)


def main() -> int:
    test_audio_hold()
    test_face_region_scale()
    print(f"\n== {PASS}/{PASS + FAIL} PASS ==")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
