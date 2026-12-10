"""活体核验弹窗的离线回归（不连服务端、不开摄像头）。

做法：用一个假 pipe 顶掉真实链路，手工驱动 `LivenessDialog._poll()`，
把"抓帧 → 满 10 帧提交 → 服务端推进 next_idx → 出结论"这条线跑通。

    python tools\\test_liveness_dialog.py
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication  # noqa: E402

from client.ui import LivenessDialog  # noqa: E402

RESULTS: list[tuple[bool, str]] = []


def check(ok: bool, name: str) -> None:
    RESULTS.append((bool(ok), name))
    print(("PASS  " if ok else "FAIL  ") + name)


class FakePipe:
    def __init__(self) -> None:
        self.snap = SimpleNamespace(
            liveness_status="running",
            liveness_passed=None,
            liveness_actions="mouth,turn_left",
            liveness_next=0,
            liveness_note="",
            liveness_retry=False,
            liveness_seq=-1,
            liveness_msg="",
        )
        self.started = 0
        self.segments: list[tuple[int, str, int]] = []
        self.cancelled = 0
        self._n = 0
        self._jpeg = b""

    def start_liveness(self) -> bool:
        self.started += 1
        return True

    def send_liveness_segment(self, index: int, action: str, frames: list[str]) -> bool:
        self.segments.append((index, action, len(frames)))
        return True

    def cancel_liveness(self) -> bool:
        self.cancelled += 1
        return True

    def liveness_snapshot(self) -> bytes | None:
        # 每次给一张"新"帧：弹窗按字节变化去重，重复帧不会被重复计数
        self._n += 1
        self._jpeg = b"\xff\xd8" + bytes([self._n % 256]) * 32 + b"\xff\xd9"
        return self._jpeg


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv[:1])
    pipe = FakePipe()
    dlg = LivenessDialog(pipe, None)
    dlg.timer.stop()  # 手工驱动，别让定时器和断言抢时序

    check(pipe.started == 1, "打开即发起一次挑战（只发一次）")

    # 用假时钟驱动：真等 6 秒倒数 + 3.2 秒连拍，测试就没法跑了
    clock = [0.0]
    dlg._now = lambda: clock[0]

    # 第一段先进"倒数"阶段：真人需要时间做准备，不能挑战一到就开始连拍
    # （2026-11-29 真机上一按就抓，抓到的全是"还没张嘴"的帧，被判 2103）
    dlg._poll()
    check(dlg._phase == "lead", "动作列表到手后先进入倒数阶段")
    clock[0] += dlg.LEAD_S + 0.5
    dlg._poll()
    check(dlg._phase == "grab", "倒数结束后才进入连拍")

    # 连拍必须录满 GRAB_S：转头要好 2 秒，1 秒窗口只抓得到前半段
    for _ in range(6):
        dlg._poll()
        clock[0] += 0.25
    check(len(pipe.segments) == 0, "没录满 " + f"{dlg.GRAB_S}" + " 秒不提交")

    clock[0] += dlg.GRAB_S
    for _ in range(6):
        dlg._poll()
        clock[0] += 0.25
    check(len(pipe.segments) == 1, "录满时长后只提交一段")
    if pipe.segments:
        idx, action, n = pipe.segments[0]
        check(idx == 0 and action == "mouth", "第一段提交的是 index=0 / mouth")
        check(n >= 6, f"每段至少 6 帧（实际 {n}）")

    # 重复帧不该继续累加：同一张 JPEG 反复读，batch 不再增长
    before = len(dlg._batch)
    for _ in range(5):
        dlg.pipe.liveness_snapshot = lambda: b"same"
        dlg._poll()
        clock[0] += 0.25
    check(len(dlg._batch) == before, "同一帧重复读不会重复计数")

    pipe.snap.liveness_next = 1
    dlg._poll()
    check(dlg._idx == 1 and dlg._phase != "sent", "服务端推进 next_idx 后才进入第二段")

    # 连续两次"同样没做到"：文本一模一样，但 seq 不同，必须都当成新回包
    # 并各自触发一次重做——按文本去重会让界面永远停在"等结论…"（真机踩过）
    dlg._phase = "sent"
    pipe.snap.liveness_retry = True
    pipe.snap.liveness_msg = "code=2103 未检测到「向左转头」动作"
    pipe.snap.liveness_seq = 7
    tries_before = dlg._tries
    dlg._poll()
    first_tries = dlg._tries
    check(first_tries == tries_before + 1, "第一次 2103 触发重做")
    dlg._phase = "sent"
    pipe.snap.liveness_seq = 8      # 同样的文本，新的回包
    dlg._poll()
    check(dlg._tries == first_tries + 1, "同样的文本但新 seq 也触发重做")
    pipe.snap.liveness_retry = False
    pipe.snap.liveness_seq = 9

    pipe.snap.liveness_status = "failed"
    pipe.snap.liveness_note = "code=2103 未检测到「张嘴」动作"
    dlg._poll()
    check(dlg.result_passed is False, "失败结论落到 result_passed=False")
    check("2103" in dlg.detail.text(), "失败原因展示给用户（不是只说'失败'）")
    check(dlg.timer.isActive() is False, "出结论后停止轮询")

    # 通过分支
    pipe2 = FakePipe()
    dlg2 = LivenessDialog(pipe2, None)
    dlg2.timer.stop()
    pipe2.snap.liveness_status = "passed"
    pipe2.snap.liveness_note = ""
    dlg2._poll()
    check(dlg2.result_passed is True, "通过分支 result_passed=True")

    # 取消
    pipe3 = FakePipe()
    dlg3 = LivenessDialog(pipe3, None)
    dlg3.timer.stop()
    dlg3._cancel()
    check(pipe3.cancelled == 1, "取消时通知服务端销毁挑战")

    bad = [n for ok, n in RESULTS if not ok]
    print()
    print(f"{len(RESULTS) - len(bad)}/{len(RESULTS)} PASS")
    return 0 if not bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
