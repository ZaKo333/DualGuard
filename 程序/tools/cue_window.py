"""提示窗：给被录的人看的大字倒计时（"准备 3/2/1 → 说第 1/4 段 6 秒 → 停 5 秒 …"）。

为什么不做声音提示：我们录的是**整机回环**，任何从扬声器放出来的提示音都会
被原样录进样本里，等于往真样本里注入了合成信号。所以只用视觉提示。

为什么独立进程：录制线程里跑 WGC 回调，再把 Qt 事件循环塞进同一进程容易互相
拖住（WGC 的 on_frame_arrived 是另一套线程模型）。分成两个进程，谁也干扰不到谁。

用法（一般由 tools/record_take.py 拉起，不用手工开）：

    python tools\\cue_window.py --segments 4 --seg 6 --gap 5 --lead 3
"""

from __future__ import annotations

import sys
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget

BG = "#101318"
FG = "#e6e9ee"
OK = "#37d67a"
WARN = "#ffb020"
DIM = "#8a9199"


class Cue(QWidget):
    def __init__(self, segments: int, seg: float, gap: float, lead: float,
                 scripts: list[str] | None = None) -> None:
        super().__init__()
        self.segments = max(1, int(segments))
        self.seg = float(seg)
        self.gap = float(gap)
        self.lead = float(lead)
        self.scripts = scripts or []
        self.t0 = time.perf_counter()
        self.done = False

        self.setWindowFlags(
            Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
        )
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setStyleSheet(f"background:{BG};")
        # 有稿子时窗口要高得多：稿子要能整段读下来，不能让人低头看别处。
        self.resize(760, 460 if self.scripts else 240)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        self.title = QLabel("准备")
        self.title.setAlignment(Qt.AlignCenter)
        self.title.setFont(QFont("Microsoft YaHei", 30, QFont.Bold))
        self.title.setStyleSheet(f"color:{FG};")
        self.sub = QLabel("")
        self.sub.setAlignment(Qt.AlignCenter)
        self.sub.setFont(QFont("Microsoft YaHei", 15))
        self.sub.setStyleSheet(f"color:{DIM};")
        lay.addWidget(self.title)
        lay.addWidget(self.sub)

        self.script = QLabel("")
        self.script.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.script.setWordWrap(True)
        self.script.setFont(QFont("Microsoft YaHei", 17))
        self.script.setStyleSheet(f"color:{FG}; line-height:150%;")
        if self.scripts:
            lay.addSpacing(10)
            lay.addWidget(self.script, 1)

        self._place()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(80)
        self._tick()

    def _place(self) -> None:
        scr = QApplication.primaryScreen().availableGeometry()
        self.move(scr.center().x() - self.width() // 2, scr.top() + 24)

    def _plan(self) -> list[tuple[float, float, str, str, str]]:
        """返回 [(起, 止, 标题, 副标题, 颜色)]，时间段是相对开始录制的秒数。"""
        out: list[tuple[float, float, str, str, str]] = []
        t = 0.0
        if self.lead > 0:
            out.append((t, t + self.lead, "准备", "别说话，看着镜头", WARN))
            t += self.lead
        for i in range(self.segments):
            out.append((t, t + self.seg, f"说第 {i + 1}/{self.segments} 段", "正常语速，说满这一段", OK))
            t += self.seg
            if i < self.segments - 1 and self.gap > 0:
                out.append((t, t + self.gap, "停", "闭嘴，等下一段", DIM))
                t += self.gap
        out.append((t, t + 2.0, "结束", "可以停了", FG))
        return out

    def _tick(self) -> None:
        now = time.perf_counter() - self.t0
        for start, end, title, sub, color in self._plan():
            if start <= now < end:
                left = end - now
                self.title.setText(f"{title}  {left:.1f}s")
                self.title.setStyleSheet(f"color:{color};")
                self.sub.setText(sub)
                if self.scripts:
                    # 稿子只在"说第 i 段"时显示：停顿和准备阶段显示稿子会让人提前念。
                    idx = self._seg_index(title)
                    self.script.setText(self.scripts[idx] if idx is not None and idx < len(self.scripts) else "")
                return
        if not self.done:
            self.done = True
            self.title.setText("完成")
            self.sub.setText("已停止录制")
            self.script.setText("")
            QTimer.singleShot(1200, self.close)

    def _seg_index(self, title: str) -> int | None:
        """把"说第 3/4 段"这种标题解析回段号（0 基）。"""
        if not title.startswith("说第"):
            return None
        try:
            return int(title.split("第")[1].split("/")[0]) - 1
        except (IndexError, ValueError):
            return None


def load_scripts(path: str | None) -> list[str]:
    """读稿子：空行分隔的段落即四段文案。用 utf-8-sig 兼容记事本存的 BOM。"""
    if not path:
        return []
    from pathlib import Path

    text = Path(path).read_text(encoding="utf-8-sig")
    blocks = [b.strip() for b in text.replace("\r\n", "\n").split("\n\n")]
    return [b for b in blocks if b]


def main() -> int:
    seg = 6.0
    gap = 5.0
    lead = 3.0
    segments = 4
    scripts_path: str | None = None
    args = sys.argv[1:]
    for i, a in enumerate(args):
        if a == "--segments":
            segments = int(args[i + 1])
        elif a == "--seg":
            seg = float(args[i + 1])
        elif a == "--gap":
            gap = float(args[i + 1])
        elif a == "--lead":
            lead = float(args[i + 1])
        elif a == "--scripts":
            scripts_path = args[i + 1]

    app = QApplication(sys.argv)
    w = Cue(segments, seg, gap, lead, load_scripts(scripts_path))
    w.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
