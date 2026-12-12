# -*- coding: utf-8 -*-
"""把一张图全屏铺在黑底上显示 N 秒，方便用手机拍"真正静止的拍屏样本"。

用法：
    python tools/show_image.py --image ..\鉴真基线测试\视频\R1\<xxx>.jpg --seconds 120

为什么需要它：要验证"拍到的是照片"这条判据，样本必须**真的不动**——页面不滚、
不播放、不缩放。用这个窗口显示，屏幕内容就是一张静止图，只剩下屏幕刷新与相机的
拍频在动（摩尔纹闪烁），那是我们要的"照片"信号。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import cv2
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QImage, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QLabel

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from shared.imgio import imread  # noqa: E402


def to_qpix(img) -> QPixmap:
    rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
    h, w, _ = rgb.shape
    qimg = QImage(rgb.data, w, h, 3 * w, QImage.Format_RGB888).copy()
    return QPixmap.fromImage(qimg)


class Fullscreen(QLabel):
    def __init__(self, pix: QPixmap, seconds: float, title: str, windowed: int = 0,
                 motion: bool = False):
        super().__init__()
        self.setWindowTitle(title)
        self.setAlignment(Qt.AlignCenter)
        self.setStyleSheet("background:#000;")
        # resizeEvent 会在 setWindowState 里同步派发到 _apply()，
        # 而 _apply 要读 self._pix —— 先落字段再动窗口状态，否则 AttributeError。
        self._pix = pix
        if windowed > 0:
            # 半屏窗口：给"演示检查单"当靶子用。全屏窗在 WGC 里是另一块表面，
            # 而检查单要求"窗口 ≤1000 宽"，所以这里不做全屏。
            side = max(240, int(windowed))
            self.resize(side, side)
        else:
            self.setWindowState(Qt.WindowFullScreen)
            self.setCursor(Qt.BlankCursor)      # 别让鼠标停在画面上被拍进去
        self._apply()
        if motion:
            # WGC 只在窗口重绘时出帧。纯静帧靶子只能收到 1 帧，
            # 复核器凑不满一批 → 永远没有分数。这里让内容每 120ms 抖 1px，
            # 肉眼无感，但足以让合成器重绘。
            self._motion = QTimer(self)
            self._motion.timeout.connect(self._jitter)
            self._motion.start(120)
            self._seed = 0
        QTimer.singleShot(int(max(1.0, seconds) * 1000), self.close)

    def _jitter(self) -> None:
        """整块内容平移 1px 并回弹——只为了让窗口重绘，不改变画面内容。"""
        self._seed = (self._seed + 1) % 2
        if self._pix.isNull():
            return
        pm = self._pix.scaled(self.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation)
        canvas = QPixmap(self.size())
        canvas.fill(Qt.black)
        painter = QPainter(canvas)
        painter.drawPixmap((self.width() - pm.width()) // 2 + self._seed,
                           (self.height() - pm.height()) // 2, pm)
        painter.end()
        self.setPixmap(canvas)

    def _apply(self) -> None:
        if self._pix.isNull():
            return
        self.setPixmap(self._pix.scaled(self.size(), Qt.KeepAspectRatio,
                                        Qt.SmoothTransformation))

    def resizeEvent(self, ev):                    # noqa: N802
        super().resizeEvent(ev)
        self._apply()

    def keyPressEvent(self, ev):                  # noqa: N802
        if ev.key() in (Qt.Key_Escape, Qt.Key_Q):
            self.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", required=True)
    ap.add_argument("--seconds", type=float, default=120.0)
    ap.add_argument("--title", default="静帧靶子")
    ap.add_argument("--windowed", type=int, default=0,
                    help="窗口边长（像素）。>0 时开普通窗口而不是全屏，"
                         "给 tools\\demo_check.py 当靶子用（检查单要求窗口 ≤1000 宽）")
    ap.add_argument("--motion", action="store_true",
                    help="每 120ms 抖动 1px 逼 WGC 出帧。纯静帧靶子只能被采到 1 帧，"
                         "复核器凑不满一批就永远没有分数；截图对账/演示需要开这个")
    args = ap.parse_args()
    img = imread(Path(args.image))
    if img is None:
        print(f"[FAIL] 读不到 {args.image}")
        return 1
    # QLabel/QWidget 必须配 QApplication；只用 QGuiApplication 会抛
    # "QWidget: Cannot create a QWidget without QApplication"。
    app = QApplication(sys.argv)
    w = Fullscreen(to_qpix(img), args.seconds, args.title, args.windowed,
                   motion=args.motion)
    w.show()
    mode = f"窗口 {args.windowed}px" if args.windowed > 0 else "全屏"
    print(f"已{mode}显示 {args.image}（{img.shape[1]}x{img.shape[0]}），"
          f"标题「{args.title}」，{args.seconds:.0f} 秒后自动关闭")
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
