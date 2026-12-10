"""验证「框选人像 / 自动定位」这条人工覆盖路径。

为什么不在真实桌面上点按钮：本机常驻全屏游戏，`SetForegroundWindow` 会被系统拒绝，
鼠标点经常落到别的窗口上。这里用事件级测试把 RoiPicker 的状态机钉死——它管的是
"拖出来的矩形怎么变成 ROI"，这部分逻辑跟窗口是否在最前无关。

覆盖：
  1. 正常拖框 → picked 信号，矩形正确
  2. 3x3 的抖动框 → cancelled（不能被当成"锁了一个 3 像素的框"）
  3. 只按不拖 → cancelled
  4. Esc → cancelled
  5. VideoSource.set_roi((...)) 关掉自动定位；set_roi(None) 恢复自动

用法：
    python tools/test_roi_picker.py
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QEvent, QPointF, QRect, Qt  # noqa: E402
from PySide6.QtGui import QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from client.ui import RoiPicker  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok, detail))


def _mouse(picker: RoiPicker, kind: QEvent.Type, x: int, y: int) -> None:
    ev = QMouseEvent(kind, QPointF(x, y), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
    if kind == QEvent.MouseButtonPress:
        picker.mousePressEvent(ev)
    elif kind == QEvent.MouseMove:
        picker.mouseMoveEvent(ev)
    else:
        picker.mouseReleaseEvent(ev)


def case_drag(app: QApplication) -> None:
    picker = RoiPicker(QRect(0, 0, 800, 600))
    got: list[object] = []
    picker.picked.connect(lambda r: got.append(r))
    picker.cancelled.connect(lambda: got.append("cancelled"))
    picker.show()
    _mouse(picker, QEvent.MouseButtonPress, 100, 120)
    _mouse(picker, QEvent.MouseMove, 260, 420)
    _mouse(picker, QEvent.MouseButtonRelease, 260, 420)
    # Qt 的 QRect(topLeft, bottomRight) 两端都含，所以 160 会得到宽 161；差 1 像素
    # 对 ROI 没有实际影响，测试按"落在 160~161"判，别为了一个像素去改交互手感
    ok = (len(got) == 1 and isinstance(got[0], QRect)
          and 160 <= got[0].width() <= 161 and 300 <= got[0].height() <= 301)
    check("正常拖框 160x300 → picked", ok, f"got={got}")


def case_tiny(app: QApplication) -> None:
    picker = RoiPicker(QRect(0, 0, 800, 600))
    got: list[object] = []
    picker.picked.connect(lambda r: got.append(r))
    picker.cancelled.connect(lambda: got.append("cancelled"))
    picker.show()
    _mouse(picker, QEvent.MouseButtonPress, 50, 50)
    _mouse(picker, QEvent.MouseMove, 53, 53)
    _mouse(picker, QEvent.MouseButtonRelease, 53, 53)
    check("3x3 抖动 → cancelled", got == ["cancelled"], f"got={got}")


def case_click_only(app: QApplication) -> None:
    picker = RoiPicker(QRect(0, 0, 800, 600))
    got: list[object] = []
    picker.picked.connect(lambda r: got.append(r))
    picker.cancelled.connect(lambda: got.append("cancelled"))
    picker.show()
    _mouse(picker, QEvent.MouseButtonPress, 200, 200)
    _mouse(picker, QEvent.MouseButtonRelease, 200, 200)
    check("只按不拖 → cancelled", got == ["cancelled"], f"got={got}")


def case_esc(app: QApplication) -> None:
    from PySide6.QtGui import QKeyEvent

    picker = RoiPicker(QRect(0, 0, 800, 600))
    got: list[object] = []
    picker.picked.connect(lambda r: got.append(r))
    picker.cancelled.connect(lambda: got.append("cancelled"))
    picker.show()
    picker.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier))
    check("Esc → cancelled", got == ["cancelled"], f"got={got}")


def case_set_roi() -> None:
    from client.capture import VideoSource

    vs = VideoSource(hwnd=1)
    vs.set_roi((10, 20, 100, 200), note="手动框选")
    manual_ok = vs.roi == (10, 20, 100, 200) and vs.auto_roi is False and "手动" in vs.roi_note
    vs.set_roi(None)
    auto_ok = vs.roi is None and vs.auto_roi is True and vs.roi_note == ""
    check("set_roi 手动锁定 + 恢复自动", manual_ok and auto_ok,
          f"manual={manual_ok} auto={auto_ok}")
    # 负数/过小尺寸必须被夹住，否则 np 切片会得到空图，整帧静默丢掉
    vs.set_roi((-5, -5, 1, 1))
    clamp_ok = vs.roi == (0, 0, 8, 8)
    check("set_roi 夹紧非法尺寸", clamp_ok, f"roi={vs.roi}")


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv[:1])
    case_drag(app)
    case_tiny(app)
    case_click_only(app)
    case_esc(app)
    case_set_roi()

    print()
    bad = 0
    for name, ok, detail in RESULTS:
        print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  {detail}" if not ok else ""))
        bad += 0 if ok else 1
    print()
    print("[PASS] 人工框选路径符合预期" if not bad else f"[FAIL] {bad} 项不通过")
    return 0 if not bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
