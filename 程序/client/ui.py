"""桌面客户端界面（PySide6）。

设计取舍：
  - 采集与网络全部在后台线程的 asyncio 事件循环里跑，界面只收快照、只管画。
    绝不在 UI 线程里碰 WGC/soundcard，否则窗口一拖动，采集就卡。
  - 红色告警是独立置顶小窗，因为它必须在用户盯着会议窗口时也能被看见；
    主窗口缩小到托盘时小窗仍然出现。
  - 人脸通道没接入时显示"未接入"而不是 0 —— 0 会被当成"真人"，这是会害人的假信息。
"""

from __future__ import annotations

import asyncio
import base64
import logging
import os
import re
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtGui import QFont, QImage, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from client import consent
from client.pipeline import Pipeline, Snapshot
from shared.config import get, load_client


class ElidedLabel(QLabel):
    """单行标签，放不下时用"…"截断，绝不把窗口撑宽。

    为什么需要它：音频卡片那行会把分数、解释、状态串在一条里
    （`-240 dBFS · p=0.989（未参与判定…）（静音中…）`），QLabel 默认按整串
    算 sizeHint，窗口就被这一行越拉越宽（2026-11-30 实测 996→1332px）。
    截断而不是换行：这几行是"扫一眼"的信息，换行会把三张卡片的高度拉得不齐。
    完整内容放在 tooltip 里，需要时鼠标停一下就能看全。
    """

    def __init__(self, text: str = "", parent=None) -> None:
        super().__init__("", parent)
        self._full = ""
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setMinimumWidth(0)
        self.setText(text)

    def setText(self, text: str) -> None:  # noqa: N802 —— Qt 命名
        self._full = text or ""
        self.setToolTip(self._full)
        self._apply()

    def full_text(self) -> str:
        return self._full

    def resizeEvent(self, ev) -> None:  # noqa: N802
        super().resizeEvent(ev)
        self._apply()

    def _apply(self) -> None:
        if not self._full:
            super().setText("")
            return
        fm = self.fontMetrics()
        avail = max(0, self.width() - 2)
        if avail <= 0:
            super().setText(self._full)
            return
        super().setText(fm.elidedText(self._full, Qt.ElideRight, avail))

ACCENT = "#4fc3f7"
OK = "#2ecc71"
WARN = "#f1c40f"
BAD = "#e74c3c"
MUTED = "#8a8f98"

log = logging.getLogger("client")


def setup_logging() -> Path:
    """打包成 exe 后没有控制台，出错只能靠文件日志。

    日志落在 %LOCALAPPDATA%\\ShenYingGuard\\client.log —— 用户抱怨"点了没反应"时，
    让他把这个文件发过来，比远程猜半天强。
    """
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "ShenYingGuard"
    base.mkdir(parents=True, exist_ok=True)
    path = base / "client.log"
    handlers: list[logging.Handler] = [logging.FileHandler(path, encoding="utf-8")]
    if sys.stderr is not None:  # 有控制台（源码直跑）就同时打到屏幕
        handlers.append(logging.StreamHandler())
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s | %(message)s",
        handlers=handlers,
        force=True,
    )
    return path



# ---------------------------------------------------------------- 后台引擎


class Engine(QThread):
    hello = Signal(dict)
    snapshot = Signal(object)
    score = Signal(dict)
    failed = Signal(str)

    def __init__(self, cfg: dict, hwnd: int | None) -> None:
        super().__init__()
        self.cfg = cfg
        self.hwnd = hwnd
        self.pipe: Pipeline | None = None
        self._stopping = False

    def attach(self, pipe: Pipeline) -> None:
        self.pipe = pipe

    def run(self) -> None:  # noqa: D401
        try:
            pipe = Pipeline(
                self.cfg,
                self.hwnd,
                on_hello=self.hello.emit,
                on_score=self.score.emit,
                on_snapshot=self.snapshot.emit,
            )
            self.attach(pipe)
            log.info("引擎启动 hwnd=%s", self.hwnd)
            asyncio.run(pipe.run())
            log.info("引擎正常退出")
        except Exception as e:  # noqa: BLE001
            log.exception("引擎异常退出")
            self.failed.emit(f"{type(e).__name__}: {e}\n{traceback.format_exc(limit=3)}")


# ---------------------------------------------------------------- 框选人像


class RoiPicker(QWidget):
    """盖在目标窗口上的半透明框选层。

    为什么要有它：自动定位再聪明也会判错——共享屏幕时整块屏幕都在动、两个人同时
    说话、发言人切走了但动画还在。这时候让用户拖一个框，比调十个参数都快，而且
    用户永远比算法清楚"要检测的是哪个人"。
    """

    picked = Signal(object)   # QRect（相对客户区，逻辑像素）
    cancelled = Signal()

    def __init__(self, geometry: "QRect", hint: str = "") -> None:  # noqa: F821
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setGeometry(geometry)
        self._origin = None
        self._rect = None
        self._hint = hint or "拖动框住要检测的那个人 · Esc 取消"

    def paintEvent(self, ev) -> None:  # noqa: ANN001, N802
        from PySide6.QtGui import QColor, QPainter, QPen

        p = QPainter(self)
        p.fillRect(self.rect(), QColor(0, 0, 0, 110))
        if self._rect:
            r = self._rect.normalized()
            # 框内打亮：让用户看清"这一块会被送去检测"
            p.setCompositionMode(QPainter.CompositionMode_Clear)
            p.fillRect(r, Qt.transparent)
            p.setCompositionMode(QPainter.CompositionMode_SourceOver)
            p.setPen(QPen(QColor(79, 195, 247), 2))
            p.drawRect(r)
        p.setPen(QColor(255, 255, 255))
        p.drawText(20, 30, self._hint)

    def mousePressEvent(self, ev) -> None:  # noqa: ANN001, N802
        self._origin = ev.position().toPoint()
        self._rect = None
        self.update()

    def mouseMoveEvent(self, ev) -> None:  # noqa: ANN001, N802
        if self._origin is None:
            return
        from PySide6.QtCore import QRect

        self._rect = QRect(self._origin, ev.position().toPoint())
        self.update()

    def mouseReleaseEvent(self, ev) -> None:  # noqa: ANN001, N802
        if self._rect is None:
            self.cancelled.emit()
            self.close()
            return
        r = self._rect.normalized()
        if r.width() < 24 or r.height() < 24:
            self.cancelled.emit()      # 手抖点了一下，别当成"选了个 3x3 的框"
            self.close()
            return
        self.picked.emit(r)
        self.close()

    def keyPressEvent(self, ev) -> None:  # noqa: ANN001, N802
        if ev.key() == Qt.Key_Escape:
            self.cancelled.emit()
            self.close()


# ---------------------------------------------------------------- 告警小窗


class AlertWindow(QWidget):
    def __init__(self) -> None:
        super().__init__(None, Qt.WindowStaysOnTopHint | Qt.FramelessWindowHint | Qt.Tool)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setStyleSheet(f"background:{BAD}; border-radius:10px;")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 14, 18, 14)
        self.title = QLabel("疑似 AI 合成")
        self.title.setStyleSheet("color:white; font-size:16px; font-weight:700;")
        self.body = QLabel("")
        self.body.setStyleSheet("color:#ffe9e9; font-size:12px;")
        lay.addWidget(self.title)
        lay.addWidget(self.body)
        self.hide()

    def flash(self, text: str, msec: int = 6000) -> None:
        self.body.setText(text)
        self.adjustSize()
        self.move(40, 40)
        self.show()
        self.raise_()
        QTimer.singleShot(msec, self.hide)


# ---------------------------------------------------------------- 隐私与授权


def _consent_text(server_url: str) -> str:
    secure = server_url.startswith("wss://")
    transport = (
        "wss（TLS 加密传输）" if secure
        else "ws（<b>明文传输</b>，只在把服务端放在本机或可信内网时才可接受）"
    )
    return f"""
<h3 style="color:{ACCENT}; margin:0 0 8px 0">开始监测前，请先看清楚会上传什么</h3>

<p><b>会上传的数据</b></p>
<ul>
  <li><b>人像区域的画面</b>：只截取会议窗口里被判定为人像的那块区域，约每秒 4 帧，
      JPEG 压缩后上传。整块屏幕、其它窗口、桌面内容都不会上传。</li>
  <li><b>电脑正在播放的声音</b>（系统回环）：会议里所有人说话的声音、正在播的音频，
      转成 16kHz 单声道 PCM 上传；检测到静音时几乎不发。</li>
  <li>会话标识、时间戳、字节数等链路统计信息。</li>
</ul>

<p><b>上传到哪里</b></p>
<ul>
  <li>服务器：<code>{server_url}</code></li>
  <li>传输方式：{transport}</li>
</ul>

<p><b>服务器会做什么</b></p>
<ul>
  <li>对上传的音视频计算"AI 合成"的置信度，并把分数实时回传。</li>
  <li>当前版本<b>不落盘保存</b>原始音视频帧；若后续版本要保存，会另做一次告知。</li>
</ul>

<p><b>不会做的事情</b></p>
<ul>
  <li>不采集麦克风、不录屏、不上传文件、不读其它程序的数据。</li>
  <li>不把数据用于训练，除非另有明确告知。</li>
</ul>

<p style="color:{WARN}"><b>需要你自己确认的一点</b></p>
<p>会议里还有其他人。对他人进行录音录像/实时分析，多数地区要求<b>事先告知并取得同意</b>。
请自行确认这场会议允许你这样做，这份弹窗只代表你自己的授权，不能替参会其他人做主。</p>

<p><b>怎么反悔</b></p>
<p>随时点界面上的「隐私说明」→「撤回同意」，或删除
<code>{consent.consent_path()}</code>，下次监测会重新询问。</p>

<p style="color:{MUTED}">本机记录路径：<code>{consent.consent_path()}</code></p>
"""


class ConsentDialog(QDialog):
    """首次运行的上传告知；也可作为只读的隐私说明打开（带撤回入口）。

    设计取舍：同意按钮默认禁用，必须勾选后才可点。这不是为了多一次点击——
    "上传音视频"这件事必须由一个明确的、看得见的动作来授权，不能靠默认勾选。
    """

    def __init__(self, parent, server_url: str, read_only: bool = False) -> None:  # noqa: ANN001
        super().__init__(parent)
        self.read_only = read_only
        self.revoked = False
        self.setWindowTitle("隐私说明与授权" if read_only else "开始前请授权")
        self.setMinimumSize(620, 560)
        self.setStyleSheet(
            f"QDialog {{ background:#12151a; }} QLabel, QCheckBox, QTextBrowser {{ color:#e6e8eb; }}"
        )
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(10)

        view = QTextBrowser()
        view.setOpenExternalLinks(False)
        view.setHtml(_consent_text(server_url))
        view.setStyleSheet(
            "QTextBrowser { background:#0d1014; border:1px solid #23282e; border-radius:8px;"
            " padding:10px; color:#dfe4ea; }"
        )
        lay.addWidget(view, 1)

        self.chk = QCheckBox("我已知情，并同意在监测期间把上述音视频数据上传到该服务器")
        self.chk.toggled.connect(self._on_toggle)
        if not read_only:
            lay.addWidget(self.chk)

        box = QDialogButtonBox()
        if read_only:
            btn_revoke = QPushButton("撤回同意")
            btn_revoke.setStyleSheet(f"background:{BAD}; color:white; border:none; padding:6px 12px;")
            btn_revoke.clicked.connect(self._do_revoke)
            box.addButton(btn_revoke, QDialogButtonBox.ActionRole)
            btn_close = box.addButton("关闭", QDialogButtonBox.RejectRole)
            btn_close.clicked.connect(self.reject)
            if consent.is_accepted():
                self.chk.setChecked(True)
                self.chk.setText(f"已授权（{consent.accepted_at()}）")
                self.chk.setEnabled(False)
        else:
            self.btn_ok = box.addButton("请先勾选上方确认", QDialogButtonBox.AcceptRole)
            self.btn_ok.setEnabled(False)
            # 禁用态只靠颜色区分不明显（深色主题下看着一样是蓝的），直接把字也换掉，
            # 免得用户以为"点了没反应"
            self._ok_enabled_style = (
                f"background:{ACCENT}; color:#06121a; font-weight:600; border:none; padding:6px 14px;"
            )
            self._ok_disabled_style = (
                "background:#23282e; color:#6b7280; font-weight:600; border:none; padding:6px 14px;"
            )
            self.btn_ok.setStyleSheet(self._ok_disabled_style)
            btn_no = box.addButton("不同意，退出", QDialogButtonBox.RejectRole)
            btn_no.clicked.connect(self.reject)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        lay.addWidget(box)

    def _on_toggle(self, checked: bool) -> None:  # noqa: ANN001
        if not self.read_only:
            self.btn_ok.setEnabled(checked)
            self.btn_ok.setText("同意并继续" if checked else "请先勾选上方确认")
            self.btn_ok.setStyleSheet(
                self._ok_enabled_style if checked else self._ok_disabled_style
            )

    def _do_revoke(self) -> None:
        consent.revoke()
        self.revoked = True
        self.chk.setChecked(False)
        self.chk.setText("已撤回：下次开始监测会重新询问")
        self.chk.setEnabled(False)


def _mic_consent_text() -> str:
    """麦克风常开的授权文案（桌宠 P1/P2/P3）。

    2号 2026-12-06 的四个要素：只在本机转写 / 音频不出这台电脑（加粗）/
    托盘一键关且立刻停采 / 改版重问。另外补一条他没提但必须写的：
    **音频会送到本机的鉴真服务端**——同一台机器，但确实是另一个进程。
    """
    return f"""
<h3 style="color:{ACCENT}; margin:0 0 8px 0">开始监听前，先说清楚它要动麦克风</h3>

<p><b>它要一直开着麦克风</b>，用来做两件事：</p>
<ul>
  <li>把你说的话转成文字（语音识别）。识别模型<b>就在这台电脑上</b>，是本地的 onnx 文件。</li>
  <li>如果听出疑似诈骗的话术，弹一句话提醒你。</li>
</ul>

<p style="color:{BAD}; font-size:15px"><b>音频不离开这台电脑。</b></p>
<p>切出来的一句话只在本机内存里停留几秒：转成文字、算一个分数，然后丢掉。
<b>不上传、不存文件、不用于训练。</b></p>

<p><b>有一个例外，必须写清楚</b></p>
<p>每句话还会被送到<b>本机的</b>鉴真服务端（<code>127.0.0.1:20091</code>）判断"这段声音像不像合成的"。
同一台机器、不走网络；它只在内存里比对，不保存。</p>

<p><b>什么时候才真的在采</b></p>
<p>程序一直在读设备，但只有检测到人声才会切出一段（语音活动检测）。持续安静时不会产生任何音频片段，
只保留 20 毫秒一块的电平值用于显示。</p>

<p><b>怎么关</b></p>
<ul>
  <li>托盘菜单「暂停监听」——<b>立刻停止采集</b>（是关设备，不是静音）。</li>
  <li>退出程序也会释放麦克风。</li>
  <li>本程序默认<b>不开机自启</b>。</li>
</ul>

<p><b>以后改了怎么办</b></p>
<p>如果采集范围或用途变了（例如开始保存音频），会改版本号并<b>重新问你一次</b>，
不会拿这次同意去覆盖以后的改动。</p>

<p style="color:{MUTED}">本机记录路径：<code>{consent.consent_path()}</code>（只存"你同意过"这件事，不存音频）</p>
"""


class MicConsentDialog(QDialog):
    """麦克风常开的告知（与上传授权完全独立的一套文案与版本号）。"""

    def __init__(self, parent=None, read_only: bool = False) -> None:  # noqa: ANN001
        super().__init__(parent)
        self.read_only = read_only
        self.revoked = False
        self.setWindowTitle("麦克风授权" if not read_only else "麦克风说明")
        self.setMinimumSize(640, 580)
        self.setStyleSheet(
            f"QDialog {{ background:#12151a; }} QLabel, QCheckBox, QTextBrowser {{ color:#e6e8eb; }}"
        )
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(10)

        view = QTextBrowser()
        view.setOpenExternalLinks(False)
        view.setHtml(_mic_consent_text())
        view.setStyleSheet(
            "QTextBrowser { background:#0d1014; border:1px solid #23282e; border-radius:8px;"
            " padding:10px; color:#dfe4ea; }"
        )
        lay.addWidget(view, 1)

        self.chk = QCheckBox("我已知情：允许它常开麦克风做本机识别，音频不上传")
        self.chk.toggled.connect(self._on_toggle)
        if not read_only:
            lay.addWidget(self.chk)

        box = QDialogButtonBox()
        if read_only:
            btn_revoke = QPushButton("撤回麦克风授权")
            btn_revoke.setStyleSheet(f"background:{BAD}; color:white; border:none; padding:6px 12px;")
            btn_revoke.clicked.connect(self._do_revoke)
            box.addButton(btn_revoke, QDialogButtonBox.ActionRole)
            btn_close = box.addButton("关闭", QDialogButtonBox.RejectRole)
            btn_close.clicked.connect(self.reject)
            if consent.is_mic_accepted():
                self.chk.setChecked(True)
                self.chk.setText(f"已授权（{consent.mic_accepted_at()}）")
                self.chk.setEnabled(False)
        else:
            self.btn_ok = box.addButton("请先勾选上方确认", QDialogButtonBox.AcceptRole)
            self.btn_ok.setEnabled(False)
            self._ok_enabled_style = (
                f"background:{ACCENT}; color:#06121a; font-weight:600; border:none; padding:6px 14px;"
            )
            self._ok_disabled_style = (
                "background:#23282e; color:#6b7280; font-weight:600; border:none; padding:6px 14px;"
            )
            self.btn_ok.setStyleSheet(self._ok_disabled_style)
            btn_no = box.addButton("不同意，退出", QDialogButtonBox.RejectRole)
            btn_no.clicked.connect(self.reject)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        lay.addWidget(box)

    def _on_toggle(self, checked: bool) -> None:  # noqa: ANN001
        if self.read_only:
            return
        self.btn_ok.setEnabled(checked)
        self.btn_ok.setText("同意并继续" if checked else "请先勾选上方确认")
        self.btn_ok.setStyleSheet(self._ok_enabled_style if checked else self._ok_disabled_style)

    def _do_revoke(self) -> None:
        consent.revoke_mic()
        self.revoked = True
        self.chk.setChecked(False)
        self.chk.setText("已撤回：下次开监听会重新询问")
        self.chk.setEnabled(False)


def ensure_mic_consent(parent=None) -> bool:  # noqa: ANN001
    """没授权就弹窗；返回是否可以继续开麦。`--i-consent` 走 `consent.save_mic_accepted`。"""
    if consent.is_mic_accepted():
        return True
    dlg = MicConsentDialog(parent)
    if dlg.exec() != QDialog.Accepted:
        return False
    consent.save_mic_accepted({"via": "ui"})
    return True


# ---------------------------------------------------------------- 主窗口


class LivenessDialog(QDialog):
    """一次性活体核验。

    只做一次：发起挑战 → 按动作逐段抓人脸帧上传 → 出结论后销毁挑战。
    不维系"每帧都带 challenge_id/next_idx"的状态机——那会把无关状态压进
    12fps 的主链路，演示时卡一次就是全链路卡一次。
    """

    ACTION_TEXT = {
        "mouth": "张嘴",
        # 左右是"画面里的左右"，不是被验人的左右：远端视频常常是镜像的，
        # 只说"向右转头"两边会互相理解反，实测卡在 2103 两次。
        "turn_left": "向左转头（朝画面左侧）",
        "turn_right": "向右转头（朝画面右侧）",
        "blink": "眨眼",
    }

    # 倒数：留出时间让本机用户开口喊对方准备
    LEAD_S = 6.0
    # 连拍时长：转头从静止到转完实测约 2 秒，必须录满 3.2 秒才能覆盖
    # "还没动 → 正在转 → 转到位"全过程；只抓 1 秒经常只拿到前半段。
    GRAB_S = 3.2
    # 采样间隔 250ms（4fps）：12fps 全抓会攒 40 帧，上传体积和上游耗时都翻倍，
    # 而动作判定看重的是"有没有那一帧"，4fps 已经足够覆盖 3.2 秒。
    SAMPLE_S = 0.25

    def __init__(self, pipe, parent=None) -> None:
        super().__init__(parent)
        self.pipe = pipe
        self.setWindowTitle("活体核验（一次性）")
        self.setMinimumWidth(460)
        self.result_passed: bool | None = None
        self._actions: list[str] = []
        self._idx = 0
        self._batch: list[str] = []
        self._last_jpeg = b""
        self._sent = False
        self._done = False
        # 三阶段：lead（倒数，让人做准备）→ grab（连拍）→ sent（等结论）
        self._phase = "lead"
        self._t_phase = 0.0
        self._t_grab = 0.0
        self._t_last = 0.0
        self._tries = 0
        self._last_msg = ""
        self._last_seq = -1
        # 时钟留成可替换的属性：离线测试要能"快进"而不真的等 6 秒
        self._now = time.monotonic

        lay = QVBoxLayout(self)
        self.tip = QLabel("正在发起挑战…")
        self.tip.setWordWrap(True)
        font = self.tip.font()
        font.setPointSize(font.pointSize() + 2)
        self.tip.setFont(font)
        lay.addWidget(self.tip)
        self.detail = QLabel("")
        self.detail.setWordWrap(True)
        self.detail.setObjectName("k")
        lay.addWidget(self.detail)
        self.progress = QProgressBar()
        self.progress.setRange(0, int(self.GRAB_S * 10))
        self.progress.setValue(0)
        lay.addWidget(self.progress)
        self.countdown = QLabel("")
        self.countdown.setObjectName("k")
        lay.addWidget(self.countdown)
        row = QHBoxLayout()
        self.btn_cancel = QPushButton("取消")
        self.btn_cancel.clicked.connect(self._cancel)
        row.addStretch(1)
        row.addWidget(self.btn_cancel)
        lay.addLayout(row)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self._poll)
        self.timer.start(150)
        pipe.start_liveness()

    # ------------------------------------------------------------------ 轮询

    def _poll(self) -> None:
        if self._done or self.pipe is None:
            return
        snap = self.pipe.snap
        # 终局判定放在最前面：上游可能一步就把结论给出来（例如挑战直接失败），
        # 这时动作列表还没拿到，不能因为"没动作"就永远停在等待
        if snap.liveness_status in ("passed", "failed"):
            self._finish(snap.liveness_status == "passed", snap.liveness_note)
            return
        if snap.liveness_status == "running" and snap.liveness_actions and not self._actions:
            self._actions = [a for a in snap.liveness_actions.split(",") if a]
            self.tip.setText(f"请按顺序完成：{self._action_hint()}")
            self.detail.setText("把脸放进画面中央、光线正常。每一步先倒数 6 秒（够你喊对方准备），再连拍约 2 秒。")
            self._enter_lead()
        if not self._actions:
            return
        if self._idx >= len(self._actions):
            return

        if self._phase == "lead":
            left = self.LEAD_S - (self._now() - self._t_phase)
            if left > 0:
                self.countdown.setText(f"{left:.1f}s 后开始连拍，请提前做好准备")
                return
            self.countdown.setText(f"连拍中…请保持动作（录满 {self.GRAB_S:.0f} 秒）")
            self._phase = "grab"
            self._t_grab = self._now()
            self._t_last = 0.0
            return

        if self._phase == "sent":
            # 服务端推进了 next_idx 才说明这一段被接受
            if snap.liveness_next > self._idx:
                self._next_action()
                return
            # 2103 + retry：上游听懂了但这一遍没做到（嘴张得不够、头转得不够）。
            # 当"引导重做"处理，别把一次动作不到位当成"你是假的"。
            # 判"新回包"用 seq，不用消息文本——连续两次同样没做到时文本一模一样，
            # 按文本去重会让界面永远停在"等结论…"（2026-11-29 真机踩到）。
            if snap.liveness_retry and snap.liveness_seq != self._last_seq:
                self._last_seq = snap.liveness_seq
                if self._tries < 2:
                    self._tries += 1
                    self.detail.setText(f"重做本动作：{snap.liveness_msg}")
                    self._reset_attempt()
                    return
                self._finish(False, snap.liveness_msg)
            return

        # 连拍阶段：按固定间隔采样（默认 4fps），并且**必须录满 GRAB_S 秒**。
        # 转头这个动作从静止到转完实测要 2 秒左右，1 秒的窗口经常只抓到"还没动"
        # 或"转到一半"的帧，上游判不出动作。宁可多录一会儿，也不能录太短。
        now = self._now()
        elapsed = now - self._t_grab
        self.progress.setValue(min(int(elapsed * 10), self.GRAB_S * 10))
        if now - self._t_last >= self.SAMPLE_S:
            jpeg = self.pipe.liveness_snapshot()
            if jpeg and jpeg != self._last_jpeg:
                self._last_jpeg = jpeg
                self._batch.append(base64.b64encode(jpeg).decode("ascii"))
                self._t_last = now
        enough = elapsed >= self.GRAB_S and len(self._batch) >= 6
        if enough or len(self._batch) >= 16:
            action = self._actions[self._idx]
            self.pipe.send_liveness_segment(self._idx, action, self._batch)
            self._batch = []
            self._phase = "sent"
            self.detail.setText(f"已提交「{self.ACTION_TEXT.get(action, action)}」，等结论…")

    def _enter_lead(self) -> None:
        self._phase = "lead"
        self._t_phase = self._now()
        self._batch = []
        self._last_jpeg = b""
        self._last_msg = ""
        self.progress.setValue(0)
        if self._idx < len(self._actions):
            self.tip.setText(
                f"第 {self._idx + 1}/{len(self._actions)} 步："
                f"{self.ACTION_TEXT.get(self._actions[self._idx], self._actions[self._idx])}"
            )

    def _reset_attempt(self) -> None:
        self._phase = "lead"
        self._t_phase = self._now()
        self._batch = []
        self._last_jpeg = b""
        self.progress.setValue(0)

    def _next_action(self) -> None:
        """服务端确认本段动作后推进到下一段（下一段同样先倒数）。"""
        self._idx += 1
        self._sent = False
        self._batch = []
        self._tries = 0
        self.progress.setValue(0)
        if self._idx < len(self._actions):
            self._enter_lead()
            self.detail.setText("")

    def _action_hint(self) -> str:
        return " → ".join(self.ACTION_TEXT.get(a, a) for a in self._actions)

    def _finish(self, passed: bool, note: str) -> None:
        self._done = True
        self.result_passed = passed
        self.timer.stop()
        self.tip.setText("✅ 活体核验通过" if passed else "⚠️ 活体未通过")
        self.detail.setText((note or ("已标记为活体核验通过" if passed else "已标记，鉴伪继续运行"))[:300])
        self.progress.setValue(10)
        self.btn_cancel.setText("关闭")

    def _cancel(self) -> None:
        if not self._done:
            self.timer.stop()
            self.pipe.cancel_liveness()
        self.accept()


class MainWindow(QMainWindow):
    def __init__(self, cfg: dict, prefer_title: str = "", autostart: bool = False) -> None:
        super().__init__()
        self.cfg = cfg
        self.engine: Engine | None = None
        self.alert = AlertWindow()
        self._last_alerts = 0
        self._last_src: tuple | None = None
        self._last_src_t = 0.0
        self._last_recheck = ""
        self._prefer_title = prefer_title or str(get(cfg, "capture.window_title", "") or "")
        self._autostart = autostart

        self.setWindowTitle("声影鉴真 v2 · 实时音视频合成检测")
        # 2026-12-03 用户反馈"右侧信息面板不足、窗口被遮挡、还有折叠"：
        # 原来 980×620 只够塞三张卡，长句（复核 + SPSL + 眨眼 + 生成人脸…）
        # 全被 ElidedLabel 截成省略号。改成更宽更高的默认尺寸并设下限，
        # 右侧证据改用逐行表格（见 _build_ui 里的"证据明细"），不再折叠。
        self.resize(1320, 880)
        self.setMinimumSize(1180, 760)
        self._build_style()
        self._build_ui()
        self.refresh_windows()

        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick_preview)
        self.timer.start(400)

        if autostart:
            QTimer.singleShot(300, self.start)

    # ------------------------------------------------------------ 样式

    def _build_style(self) -> None:
        self.setStyleSheet(
            f"""
            QMainWindow, QWidget {{ background:#12151a; color:#e6e8eb;
                font-family:'Microsoft YaHei UI','Segoe UI'; font-size:13px; }}
            QComboBox, QPushButton {{ background:#1c2128; border:1px solid #2b3138;
                border-radius:6px; padding:6px 10px; }}
            QPushButton:hover {{ border-color:{ACCENT}; }}
            QPushButton:disabled {{ color:#5a6169; border-color:#23282e; }}
            QPushButton#primary {{ background:{ACCENT}; color:#06121a; font-weight:600; border:none; }}
            QPushButton#danger {{ background:{BAD}; color:white; font-weight:600; border:none; }}
            QPlainTextEdit {{ background:#0d1014; border:1px solid #23282e; border-radius:6px;
                color:#9aa4b2; font-family:Consolas,monospace; font-size:12px; }}
            QFrame#card {{ background:#171b21; border:1px solid #23282e; border-radius:10px; }}
            QLabel#k {{ color:{MUTED}; font-size:12px; }}
            QLabel#v {{ font-size:22px; font-weight:600; }}
            """
        )

    # ------------------------------------------------------------ 布局

    def _card(self, title: str) -> tuple[QFrame, QVBoxLayout]:
        frame = QFrame()
        frame.setObjectName("card")
        lay = QVBoxLayout(frame)
        lay.setContentsMargins(14, 12, 14, 12)
        lab = QLabel(title)
        lab.setObjectName("k")
        lay.addWidget(lab)
        return frame, lay

    def _build_ui(self) -> None:
        root = QWidget()
        self.setCentralWidget(root)
        grid = QGridLayout(root)
        grid.setContentsMargins(16, 16, 16, 16)
        grid.setSpacing(12)

        # 顶部：目标窗口
        top = QHBoxLayout()
        self.combo = QComboBox()
        self.combo.setMinimumWidth(420)
        btn_refresh = QPushButton("刷新窗口")
        btn_refresh.clicked.connect(self.refresh_windows)
        self.btn_pick = QPushButton("框选人像")
        self.btn_pick.setToolTip("在会议窗口上拖一个框，锁定要检测的那个人")
        self.btn_pick.clicked.connect(self.pick_roi)
        self.btn_auto = QPushButton("自动定位")
        self.btn_auto.setToolTip("放弃手动框选，恢复自动找人像")
        self.btn_auto.clicked.connect(self.reset_roi)
        # 活体核验已从产品链路里去掉：会议里的"对方是不是活人"由人自己判断
        # （能对答、能做约定动作，肉眼与对话就能确认），我们再摆一道动作挑战
        # 只是把误判风险挪到机器上。这里留下的价值判断是"对方的音视频是不是
        # 合成的"，那才是人判断不了的。相关代码（LivenessDialog / 服务端闸门）
        # 保留以备将来需要，但不再出现在界面上。
        # 隐私入口常驻：授权不是一次性闸门，用户随时有权查看自己同意了些什么、并撤回
        btn_privacy = QPushButton("隐私说明")
        btn_privacy.setToolTip("查看会上传哪些数据、上传到哪，并可以撤回授权")
        btn_privacy.clicked.connect(self.show_privacy)
        self.btn_start = QPushButton("开始监测")
        self.btn_start.setObjectName("primary")
        self.btn_start.clicked.connect(self.toggle)
        top.addWidget(QLabel("目标窗口"))
        top.addWidget(self.combo, 1)
        top.addWidget(btn_refresh)
        top.addWidget(self.btn_pick)
        top.addWidget(self.btn_auto)
        top.addWidget(btn_privacy)
        top.addWidget(self.btn_start)
        grid.addLayout(top, 0, 0, 1, 2)

        # 预览
        pv_frame, pv_lay = self._card("采集画面（缩略）")
        self.preview = QLabel("未开始")
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setMinimumSize(320, 200)
        self.preview.setStyleSheet("background:#0d1014; border-radius:6px; color:#5a6169;")
        pv_lay.addWidget(self.preview)
        grid.addWidget(pv_frame, 1, 0)

        # 指标区
        metrics = QVBoxLayout()
        metrics.setSpacing(10)
        f_frame, f_lay = self._card("人脸通道 p(合成)")
        self.face_val = QLabel("—")
        self.face_val.setObjectName("v")
        # 2026-12-03：小字改成**换行**，不再省略号。截断会让"生成人脸 +7.7 / ≥阈值"
        # 这种关键证据只剩半句，用户以为没显示。
        self.face_sub = QLabel("未连接")
        self.face_sub.setObjectName("k")
        self.face_sub.setWordWrap(True)
        f_lay.addWidget(self.face_val)
        f_lay.addWidget(self.face_sub)
        metrics.addWidget(f_frame)

        a_frame, a_lay = self._card("音频通道")
        self.audio_val = ElidedLabel("—")
        self.audio_val.setObjectName("v")
        self.audio_sub = QLabel("未连接")
        self.audio_sub.setObjectName("k")
        self.audio_sub.setWordWrap(True)
        a_lay.addWidget(self.audio_val)
        a_lay.addWidget(self.audio_sub)
        metrics.addWidget(a_frame)

        # 固定免责说明：不做成会消失的日志，因为它描述的是这台程序**一直**的判定方式。
        # 用户看到 0.9x 的数字时，必须同时看到"这是 3 秒一批的复核，不是逐帧"。
        self.banner = QLabel(
            "人脸/音频都靠复核器（每 8~12 秒一批），不是逐帧实时判定；阈值为经验值，待数据集标定"
        )
        self.banner.setWordWrap(True)
        self.banner.setStyleSheet("color:#8a9199; font-size:11px; padding:2px 4px;")
        metrics.addWidget(self.banner)

        s_frame, s_lay = self._card("融合判定")
        self.fused_val = QLabel("待监测")
        self.fused_val.setObjectName("v")
        self.fused_sub = QLabel("")
        self.fused_sub.setObjectName("k")
        self.fused_sub.setWordWrap(True)
        s_lay.addWidget(self.fused_val)
        s_lay.addWidget(self.fused_sub)
        metrics.addWidget(s_frame)

        # 证据明细：把原来挤在人脸小字里的五条证据拆成一行一条。
        # 理由很实际——一行塞 5 条，宽度不够就截断；拆行后每条都能看全，
        # 而且"哪条命中、哪条没命中"一眼能比出来（2026-12-03 用户截图里
        # "生成人脸 +7.7 / ≥阈值（阈…"被截断就是这个原因）。
        e_frame, e_lay = self._card("证据明细")
        e_grid = QGridLayout()
        e_grid.setContentsMargins(0, 2, 0, 0)
        e_grid.setHorizontalSpacing(10)
        e_grid.setVerticalSpacing(6)
        self.ev: dict[str, QLabel] = {}
        rows = [
            ("generated", "生成人脸"),
            ("recheck", "GenD 复核"),
            ("spsl", "频域 P1"),
            ("chan", "色度高频"),
            ("screen", "拍屏"),
            ("blink", "眨眼"),
            ("grade", "画面质感"),
        ]
        for i, (key, name) in enumerate(rows):
            lab = QLabel(name)
            lab.setObjectName("k")
            lab.setMinimumWidth(72)
            val = QLabel("—")
            val.setWordWrap(True)
            val.setStyleSheet("font-family:Consolas,monospace; font-size:12px; color:#c9d1d9;")
            e_grid.addWidget(lab, i, 0)
            e_grid.addWidget(val, i, 1)
            self.ev[key] = val
        e_grid.setColumnStretch(1, 1)
        e_lay.addLayout(e_grid)
        metrics.addWidget(e_frame)
        metrics.addStretch(1)
        grid.addLayout(metrics, 1, 1)
        self.metrics_box = metrics

        # 日志
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(400)
        grid.addWidget(self.log, 2, 0, 1, 2)

        grid.setRowStretch(1, 4)
        grid.setRowStretch(2, 3)
        # 右侧放证据明细后需要更宽：原来 3:2 时"生成人脸 +7.7 / ≥阈值（阈值 0.0）"
        # 这种行会被压到省略；改成 5:4 并且小字换行，两栏都能读全。
        grid.setColumnStretch(0, 5)
        grid.setColumnStretch(1, 4)

        self.info("先选目标窗口，再点开始监测。目标窗口不要最小化（最小化后抓不到画面）。")

    # ------------------------------------------------------------ 行为

    def info(self, text: str) -> None:
        self.log.appendPlainText(text)

    def refresh_windows(self) -> None:
        from tools.probe_windows import enum_windows

        # 桌面/任务栏/输入法这类窗口抓了没意义，先剔掉
        shell_cls = {"Progman", "WorkerW", "Shell_TrayWnd", "Windows.UI.Core.CoreWindow", "IME"}
        # 2026-12-09 14:55：全屏透明覆盖层也剔掉。NVIDIA GeForce Overlay 是 3439x1440
        # 的透明层，**面积最大**，一旦 --title 没匹配到就会顶到第一位被自动选中——
        # 抓它永远是 0 帧，现场表现像"客户端没发帧"，我今天就这么被骗了两场。
        wins = [w for w in enum_windows()
                if getattr(w, "cls", "") not in shell_cls and w.title.strip()
                and not self._is_overlay(w)]
        wins.sort(key=lambda w: -w.area)
        # 腾讯会议优先置顶，省得每次在几十个窗口里翻
        wins.sort(key=self._is_meeting, reverse=True)

        self.combo.clear()
        self._wins = wins
        for w in wins[:40]:
            label = f"{w.title[:46] or '(无标题)'}  ·  {w.exe}  ·  {w.width}x{w.height}"
            self.combo.addItem(label, w.hwnd)
        self.info(f"已列出 {self.combo.count()} 个可抓取窗口")

        if self._prefer_title and self.combo.count():
            want = self._prefer_title.lower()
            hit = next((i for i in range(self.combo.count())
                        if want in self.combo.itemText(i).lower()), None)
            if hit is not None:
                self.combo.setCurrentIndex(hit)
            else:
                # 以前这里静默停在 index 0（=面积最大的窗口），现场极难发现选错了。
                # 退回时也别挑"细长条"那种（工具条/状态栏），优先挑像正经窗口的：
                # 宽 >= 320 且 高 >= 240。一个都没有才退到第 0 项。
                pick = next((i for i in range(self.combo.count())
                             if self._looks_like_window(i)), 0)
                self.combo.setCurrentIndex(pick)
                self.info(f"⚠ 指定标题 '{self._prefer_title}' 没匹配到窗口，已退回："
                          f"{self.combo.itemText(pick)[:40]}；请在上面改选目标窗口")
        if not self.combo.count():
            self.info("没有可抓取的窗口，先把目标窗口打开并且不要最小化")

    def _looks_like_window(self, i: int) -> bool:
        """下拉第 i 项是不是一张"像窗口"的窗口（排除 1415x91 那种细长条）。"""
        hwnd = self.combo.itemData(i)
        for w in self._wins:
            if w.hwnd == hwnd:
                return w.width >= 320 and w.height >= 240
        return False

    @staticmethod
    def _is_overlay(w) -> bool:  # noqa: ANN001
        """是不是"全屏透明覆盖层"这类抓了也没内容的窗口。

        判据只认 exe 名里的 overlay/NVIDIA Share，不用窗口尺寸——DPI 与多屏下
        "面积最大"并不可靠（这正是当初误选 NVIDIA Overlay 的原因）。
        """
        exe = (getattr(w, "exe", "") or "").lower()
        title = (getattr(w, "title", "") or "").lower()
        return "overlay" in exe or "nvidia share" in exe or "overlay" in title

    @staticmethod
    def _is_meeting(w) -> bool:  # noqa: ANN001
        t = (w.title or "").lower()
        return "腾讯会议" in t or "wemeet" in (w.exe or "").lower() or "tencent meeting" in t

    def toggle(self) -> None:
        if self.engine is not None and self.engine.isRunning():
            self.stop()
        else:
            self.start()

    # -------------------------------------------------------- 隐私与授权

    def _server_url(self) -> str:
        return str(get(self.cfg, "server.url", "") or "")

    def _reset_start_button(self) -> None:
        """授权被拒时把按钮恢复成"开始监测"，否则界面停在"停止监测"上骗人。"""
        self.btn_start.setText("开始监测")
        self.btn_start.setObjectName("primary")
        self.btn_start.setStyleSheet(f"background:{ACCENT}; color:#06121a; font-weight:600; border:none;")

    def show_privacy(self) -> None:
        dlg = ConsentDialog(self, self._server_url(), read_only=True)
        dlg.exec()
        if dlg.revoked:
            self.info("已撤回授权：下次开始监测会重新询问")

    # -------------------------------------------------------- 人工框选

    @staticmethod
    def _client_geometry(hwnd: int) -> tuple[int, int, int, int] | None:
        """目标窗口客户区在屏幕上的物理矩形（左, 上, 宽, 高）。

        用客户区而不是整窗：WGC 抓到的是客户区内容，两者差着标题栏和边框。
        """
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        rect = wintypes.RECT()
        if not user32.GetClientRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
            return None
        pt = wintypes.POINT(0, 0)
        user32.ClientToScreen(wintypes.HWND(hwnd), ctypes.byref(pt))
        return pt.x, pt.y, rect.right - rect.left, rect.bottom - rect.top

    def pick_roi(self) -> None:
        from PySide6.QtCore import QRect

        if self.engine is None or self.engine.pipe is None or self.engine.pipe.video is None:
            self.info("先点「开始监测」，等画面出来后框选人像")
            return
        hwnd = self.combo.currentData()
        if not hwnd:
            self.info("没选窗口")
            return
        geo = self._client_geometry(int(hwnd))
        if geo is None:
            self.info("读不到窗口客户区（窗口可能已关闭）")
            return
        gx, gy, gw, gh = geo
        # Win32 给的是物理像素，Qt 用逻辑像素；高 DPI 下必须换算，否则框选会整体缩小
        dpr = self.devicePixelRatio() or 1.0
        rect = QRect(int(gx / dpr), int(gy / dpr), int(gw / dpr), int(gh / dpr))
        self._picker = RoiPicker(rect)
        self._picker.picked.connect(lambda r: self._on_roi_picked(r, dpr))
        self._picker.cancelled.connect(lambda: self.info("已取消框选"))
        self._picker.show()
        self._picker.raise_()
        self._picker.activateWindow()
        self.info("已铺开框选层：在会议窗口上拖动框住要检测的人像，Esc 取消")

    def _on_roi_picked(self, rect, dpr: float) -> None:  # noqa: ANN001
        pipe = self.engine.pipe if self.engine else None
        if pipe is None or pipe.video is None:
            return
        # 框选层正好盖住客户区，所以层内坐标就是相对客户区的 ROI，只需按 DPI 还原
        box = (int(rect.x() * dpr), int(rect.y() * dpr),
               int(rect.width() * dpr), int(rect.height() * dpr))
        pipe.video.set_roi(box, note="手动框选")
        self.info(f"已锁定人像区：{box[2]}x{box[3]} @ ({box[0]},{box[1]})，自动定位已关闭")

    def reset_roi(self) -> None:
        pipe = self.engine.pipe if self.engine else None
        if pipe is None or pipe.video is None:
            self.info("还没开始监测")
            return
        pipe.video.set_roi(None)
        self.info("已恢复自动定位人像")

    def start_liveness_ui(self) -> None:
        """入口已从界面移除（活体交给人工判断），保留方法仅为将来备用。"""
        pipe = self.engine.pipe if self.engine else None
        if pipe is None:
            self.info("先点「开始监测」，有画面之后才能做活体核验")
            return
        self.info("发起活体核验：一次性挑战，失败只做标记，不影响检测")
        dlg = LivenessDialog(pipe, self)
        dlg.exec()
        badge = getattr(self, "live_badge", None)
        if dlg.result_passed is True:
            if badge is not None:
                badge.setText("✅ 活体已核验")
                badge.setStyleSheet(f"color:{OK};")
            self.info("活体核验通过")
        elif dlg.result_passed is False:
            if badge is not None:
                badge.setText("⚠️ 活体未核验")
                badge.setStyleSheet(f"color:{BAD};")
            self.info("活体未通过：已标记，鉴伪继续运行")
        else:
            self.info("活体核验已取消")

    def start(self) -> None:
        hwnd = self.combo.currentData()
        if not hwnd:
            self.info("没选窗口")
            return
        # 先把授权问清楚，再碰采集器：一旦开始采集，数据就已经在本机内存里了，
        # "先跑起来再弹窗问"等于把同意变成事后追认
        if not consent.is_accepted():
            log.info("未记录授权，弹出隐私弹窗")
            dlg = ConsentDialog(self, self._server_url())
            code = dlg.exec()
            log.info("隐私弹窗返回 code=%s（Accepted=%s）", code, QDialog.Accepted)
            if code != QDialog.Accepted:
                self.info("未开始：还没有同意上传音视频（点「隐私说明」可再次查看）")
                self._reset_start_button()
                return
            consent.save_accepted({"server": self._server_url()})
            self.info(f"已记录授权：{consent.consent_path()}")
        log.info("start: hwnd=%s cfg=%s", hwnd, {k: self.cfg.get(k) for k in ("server",)})
        self.engine = Engine(self.cfg, int(hwnd))
        self.engine.hello.connect(self._on_hello)
        self.engine.snapshot.connect(self._on_snapshot)
        self.engine.failed.connect(self._on_failed)
        self.engine.start()
        self.btn_start.setText("停止监测")
        self.btn_start.setObjectName("danger")
        self.btn_start.setStyleSheet(f"background:{BAD}; color:white; font-weight:600; border:none;")
        self.info("开始采集…（首帧到达约 0.3s）")

    def stop(self) -> None:
        if self.engine is None:
            return
        pipe = self.engine.pipe
        if pipe is not None:
            pipe.stop.set()
        self.engine.wait(3000)
        self.engine = None
        self.btn_start.setText("开始监测")
        self.btn_start.setStyleSheet("")
        self.preview.setText("已停止")
        self.info("已停止")

    def _on_hello(self, hello: dict) -> None:
        backend = hello.get("face_backend") or "off"
        avail = bool(hello.get("face_available"))
        self.info(f"服务端已连接：会话 {hello.get('sid')} · 人脸后端 {backend} · "
                  f"{'可用' if avail else '不可用（只会报链路指标）'}"
                  + ("（demo 假分数）" if hello.get("demo") else ""))

    @staticmethod
    def _src_key(src: str) -> tuple | None:
        """把采集源描述压成分桶键：`自动定位人像区 131x404` → ("auto", 3, 10)。

        尺寸按 40 像素分桶，人像框的自然抖动不再触发日志；模式（自动/手动/整窗）一变就换 key。
        """
        if not src:
            return None
        mode = "manual" if "手动" in src else ("auto" if "自动" in src else "window")
        m = re.search(r"(\d+)x(\d+)", src)
        if not m:
            return (mode, 0, 0)
        return (mode, int(m.group(1)) // 40, int(m.group(2)) // 40)

    def _on_failed(self, msg: str) -> None:
        self.info(f"[错误] {msg}")
        self.stop()

    def _on_snapshot(self, s: Snapshot) -> None:
        # 自动定位现在"每帧持续跟随"，人像框本来就随人脸小幅漂移（实测 106~150 之间摆），
        # 光按尺寸分桶还是会来回跨桶刷屏。所以再叠一道时间闸：同一类变化最多 5 秒报一次。
        key = self._src_key(s.video_src)
        if key and key != self._last_src:
            now = time.monotonic()
            if self._last_src is None or now - self._last_src_t >= 5.0:
                self._last_src = key
                self._last_src_t = now
                fps_txt = f"{s.video_fps:.1f}fps" if s.video_fps > 0 else "启动中"
                self.info(f"采集画面：{s.video_src} · {fps_txt}")
        # "未接入"只在真的没有后端时说。复核器（v2.1 起是默认后端）每 8 秒才出一次
        # 结论，中间空窗期是正常的：写"未接入"会让人以为服务挂了（2026-11-30 实测误报）。
        # 大字显示的是**跨批平滑后**的分（3 批中位数）：单批复核分在真人身上能从
        # 0.07 跳到 0.81，直接显示就变成"数字乱跳"。本批原值挪到小字里，
        # 想看抖动幅度的人仍然看得到，但不会被它误导（2026-12-01 用户反馈"分数乱跳"）。
        shown = s.fused_face_smooth if s.fused_face_smooth is not None else s.face_p
        if shown is None:
            # 人脸小于服务端硬门槛（90px）时**根本没送模型**，这时候写"等待复核"
            # 会让人以为再等等就有结论——等不到的。直接说清为什么没有分。
            if getattr(s, "face_tier", "") == "too_small":
                txt = "分辨率过低"
            else:
                txt = "等待复核" if s.face_sent > 0 else "未接入"
        else:
            txt = f"{shown:.2f}"
        self.face_val.setText(txt)
        self.face_val.setStyleSheet(f"color:{self._heat(shown)};")
        sub = (f"发帧 {s.face_sent} · 回包 {s.replies} · RTT {s.rtt_ms:.0f}ms"
               f" · 采集 {s.capture_fps:.1f}fps")
        if (shown is not None and s.face_p is not None
                and abs(shown - s.face_p) >= 0.02):
            sub += f" · 本批 {s.face_p:.2f}"
        # 眨眼排在最前面：它是最短、最想让人一眼看到的一条；排在末尾会被
        # "人脸仅 64px…" 这类长提示挤成省略号（2026-12-01 实测就是这么看不见的）。
        if s.blink_state == "ok":
            sub += f" · 眨眼 {s.blink_count} 次/{s.blink_window_s}s"
        elif s.blink_state == "none":
            sub += f" · {s.blink_window_s}s 未见眨眼（降噪会抹平，仅供参考）"
        elif s.blink_state == "unknown":
            # 测不到 ≠ 没眨眼：侧脸、逆光、镜框挡眼、强降噪都测不到眼中心。
            # 这种情况必须显示"测不到"，否则等于凭空指控对方是静态图。
            sub += " · 眨眼测不到（眼睛常被遮或画面过暗）"
        if s.recapture_state == "screen_like":
            # 只作证据：平坦区高频偏高是"拍到屏幕"的物理迹象，但阈值来自单一对照样本，
            # 所以写"疑似"，不参与"是否 AI"的打分。
            sub += f" · 疑似拍到屏幕（平坦区高频 {s.recapture_hfr:.2f}）"
        gl = s.gen_like or {}
        if gl.get("state") == "gen_like":
            # 色度高频轴：同链路压缩后按清晰度分层只剩 AUC 0.506，
            # 所以这里只写"提示"，绝不参与打分（见 server/core/genlike.py 的说明）。
            sub += " · 色度高频偏高（疑似整脸生成，仅提示）"
        gd = s.generated or {}
        if gd.get("score") is not None:
            # 3 号 的判定头：本机同链路重标后阈值 0.0（真人 max −5.01 / 生成 min +5.05）。
            # enforce 模式下 state=suspected 就是"疑似整脸生成"，仍只作提示与升级复核的依据。
            sc = float(gd["score"])
            thr = float(gd.get("thr") or 0.0)
            if gd.get("state") == "suspected":
                sub += f" · 生成人脸 {sc:+.1f}（疑似整脸生成）"
            elif gd.get("mode") == "dry-run":
                sub += f" · 生成人脸 {sc:+.1f}（阈值 {thr:.1f}·观察中）"
            else:
                sub += f" · 生成人脸 {sc:+.1f}（阈值 {thr:.1f}）"
        elif gl.get("state") == "flat_like":
            sub += " · 高频被抹平（翻拍或强降噪）"
        if s.degrade_grade >= 1:
            # 对端开了美颜/降噪时，分数是被收缩过的，必须当场说清，
            # 否则用户会把"证据不足"读成"对方很干净"
            sub += f" · 画面{s.degrade_name}，分数已下调"
        if s.small_face:
            # 三档分开说：<90px 是"根本看不清"，90~130px 是"算了分但不参与判定"，
            # 130~159px 是"偏小、分数只能当参考"。不分档的话，用户会对 120px 的
            # 0.9 和 60px 的 0.9 一视同仁。
            if s.face_tier == "too_small" or (s.face_px and s.face_px < 90):
                sub += f" · 人脸仅 {s.face_px}px，分辨率过低，判定不可靠"
            elif s.face_tier == "reference":
                # T12：分数照显示，但明确告诉用户它没进融合、不会触发告警
                sub += f" · 人脸 {s.face_px}px < 130px，仅供参考（不参与判定）"
            else:
                sub += f" · 人脸 {s.face_px}px 偏小，仅供参考"
        if s.static_s >= 3.0:
            # 真人镜头永远有噪声，画面完全不动只有三种可能：AI 图冒充摄像头、
            # 截图/录像回放、或者流断了。模型看不出伪造时，这条比分数有用。
            sub += f" · 画面已静止 {s.static_s:.0f}s（疑似静态图/回放）"
        # 频域偏离：P1（高频/低频能量比）比会议域真人基线低 2.5σ 以上，说明画面
        # 被"抹平"过——屏幕翻拍、二次压缩、或强降噪都会这样。这是证据质量提示，
        # 不是定罪依据，所以只写"为什么这次分数该打折"。
        _z = (s.recheck_spsl or {}).get("z") if isinstance(s.recheck_spsl, dict) else None
        if isinstance(_z, dict):
            z1 = _z.get("P1_hf_lf")
            if isinstance(z1, (int, float)) and z1 <= -2.5:
                sub += f" · 高频比真人低 {abs(float(z1)):.1f}σ（翻拍/强降噪）"
        self.face_sub.setText(sub)
        self.face_val.setStyleSheet(
            f"color:{MUTED if s.small_face else self._heat(s.face_p)};"
        )
        self._fill_evidence(s, gd, gl, _z if isinstance(_z, dict) else {})

        dev = s.audio_device.split("(")[0][:22] or "—"
        # 大字那行只放"结论本身"（分数），把 dBFS 和解释挪到小字行。
        # 原因：这行是 28px 大字号，塞进 dBFS + 分数 + 括注必然被截断成"（未参与…"，
        # 读者看到的是一串省略号，反倒比不写更糟（2026-11-30 实测 996px 卡片撑不住）。
        notes: list[str] = []
        # 物理痕迹放最前面：它是最短、最想让人先看到的一条，排末尾会被
        # "-240 dBFS · 门控跳过 58 · 判定用 0.899" 挤成省略号。
        ev = s.audio_evidence or {}
        if ev.get("state") in ("vocoder_strong", "vocoder_like"):
            f = ev.get("features") or {}
            tag = "疑似声码器/变声" if ev.get("state") == "vocoder_strong" else "声音偏合成"
            notes.append(
                f"{tag}（平坦度 {f.get('flatness')} · 相位 {f.get('phase_coh')}）"
            )
        excluded = s.audio_weak or (bool(s.fused_basis) and "audio" not in s.fused_basis)
        if s.audio_p is not None:
            val = f"p={s.audio_p:.3f}"
            if excluded:
                # 音频被融合排除时（会议域未标定 / 低置信），不能写"判定用 x.xxx"——
                # 那个数根本没进公式，写出来等于暗示它影响了结论。
                notes.append("未参与判定（会议域待标定）")
            elif s.fused_state and s.fused_p is not None and s.fused_p < s.audio_p - 0.002:
                notes.append(f"判定用 {s.audio_p * 0.9:.3f}")
            # 此刻没声音、手上还有分：这个分来自几秒前的说话段（服务端 hold 5s）。
            # 不标出来，用户会拿"这会儿没人说话"去质疑这个 0.99。
            if s.audio_dbfs <= -50:
                notes.append("静音中，这是上一次说话段的分")
        else:
            # 没有分数时不要把上一轮的数字留着：静音段客户端不发音频，服务端也已把
            # 陈旧结论摘掉（input hold），这里就直说"无声音"，别让人以为还在分析。
            val = "无声音" if s.audio_dbfs <= -50 else f"p=—"
            if s.audio_dbfs <= -50:
                notes.append("音频通道未参与判定")
        self.audio_val.setText(val)
        self.audio_val.setStyleSheet(f"color:{OK if s.audio_dbfs > -50 else MUTED};")
        head = f"{s.audio_dbfs:.0f} dBFS · {dev}"
        if s.audio_gated:
            head += f" · 门控跳过 {s.audio_gated}"
        self.audio_sub.setText(" · ".join([head, *notes]))

        if s.fused_live == "static":
            # 非实时是独立判决：分数可能一片正常，但画面根本不动——此时
            # "正常"是最危险的读法，所以盖掉上面所有分数结论。
            self.fused_val.setText("非实时")
            self.fused_val.setStyleSheet(f"color:{BAD};")
            self.fused_sub.setText(
                f"画面静止 {s.static_s:.1f}s，对方画面不是实时采集（静态图/回放/冻结帧）"
            )
        elif s.fused_state in ("ok", "watching", "gated"):
            # 灰区不叫"可疑"。理由（2026-11-30 真机）：同一位真人，人脸复核在 0.31~0.77
            # 之间来回，正好落进灰区；写"可疑"等于用模型的抖动给人扣帽子。灰区真正的
            # 含义是"这个模型在这一档给不出判断"，所以如实写"未定"，把分数留给用户看。
            word = {"low": "正常", "grey": "未定", "high": "高危"}.get(s.fused_level, "—")
            color = {"low": OK, "grey": MUTED, "high": BAD}.get(s.fused_level, MUTED)
            # 整脸生成轴命中（2026-12-03 方案 A）：单独一条轴，命中即升「可疑」。
            # 它不改 fused p（那个数仍然只由 GenD 的分数算出），改的是结论口径：
            # "有一条独立证据说这张脸不像自然图像"——足够让人去看，不够格直接高危。
            _gen_state = (s.generated or {}).get("state")
            gen_hit = s.fused_generated_alert is not None or _gen_state == "suspected"
            gen_hit = gen_hit and s.fused_level != "high"
            if gen_hit:
                word = "可疑"
                color = BAD
            # 退化联动（2026-12-01 改口径）：以前"重度磨皮 + 正常"直接改口成"证据不足"，
            # 做法本身没错，但配上"糊会被模型读成合成"这个事实就变成罚两次——先因为糊
            # 被抬高分数，再因为糊被判不可信。用户拍板"糊≠假、以提高特征检测权重为主"，
            # 所以这里不再改口，只保留一句提示。
            soft_hint = s.degrade_grade >= 2
            self.fused_val.setText(word if s.fused_state != "gated" else "告警")
            self.fused_val.setStyleSheet(f"color:{BAD if s.fused_state == 'gated' else color};")
            # 口径必须跟服务端的 basis 走：音频被判低置信排除时，界面还写"双模态"
            # 就是在骗人——那一路根本没进公式（2026-11-30，audio_ai_threshold 上线后暴露）。
            if s.fused_basis:
                kind = "双模态" if {"face", "audio"} <= set(s.fused_basis) else "单模态"
            else:
                kind = "双模态" if s.face_p is not None and s.audio_p is not None else "单模态"
            base = (f"融合 p={'-' if s.fused_p is None else round(s.fused_p, 2)} · {kind}")
            if s.audio_weak:
                # 音频卡片已经把"未参与"写在分旁边了，这里不再重复一句——
                # 融合行也要留给分数、模态和复核结论，重复会把它挤成省略号。
                pass
            if soft_hint:
                base += " · 画面偏软（已锐化），结论以特征为准"
            # 融合分带 EMA 记忆：真人可能出现"人脸卡 0.28、融合 0.58"，用户会以为算错了。
            # 把窗口里有几批 + 本批的值写出来，等于把账本摊开（2026-12-02 用户选方案 A）。
            if (s.fused_face_smooth is not None and s.fused_p is not None
                    and s.fused_face_hist_n > 1
                    and abs(s.fused_p - s.fused_face_smooth) >= 0.05):
                base += (f" · 含 {s.fused_face_hist_n} 批记忆"
                         f"（本批 {s.fused_face_smooth:.2f}）")
            if s.fused_level == "grey" and not gen_hit:
                # 门槛从服务端下发的 fused.enter_p 读；老版本服务端没这个字段时只写"灰区"，
                # 不编一个数字（曾经写死 0.80，而实际是 0.70，现场自相矛盾）。
                _ep = getattr(s, "enter_p", None)
                _gap = f"，未达告警门槛 {_ep:.2f}" if _ep else ""
                base += f" · 分数落在灰区（{s.fused_p and round(s.fused_p, 2)}）{_gap}"
            if gen_hit:
                # 说清"是谁把它抬上来的"：融合分照旧（GenD 的数字），升到可疑的是这条独立轴。
                # 分数可能来自两处：融合层记的命中（带时间）或本帧的判定头结果，
                # 后者在没有投票（fused 为空）时也会命中，所以不能用 None 直接格式化。
                _gs = s.fused_generated_alert
                if _gs is None:
                    try:
                        _gs = float((s.generated or {}).get("score"))
                    except (TypeError, ValueError):
                        _gs = None
                if _gs is not None:
                    base += f" · 疑似整脸生成（判定头 {_gs:+.2f}，阈值 {0.00:+.2f}）"
                else:
                    base += " · 疑似整脸生成（判定头命中）"
            # 复核是"第二意见"：慢（每 2s 一次）但更稳。必须带年龄，否则 8 秒前的
            # 结论会被当成此刻的判断——那正是最容易误导人的地方。
            if s.recheck_verdict:
                age = f"{s.recheck_age_s:.0f}s前" if s.recheck_age_s >= 1 else "刚更新"
                p_txt = "-" if s.recheck_p is None else f"{s.recheck_p:.2f}"
                base += f" · 复核 {p_txt} {s.recheck_verdict}({age})"
                # 复核分是"这一批"的原始结论，进融合前还被两道聚合压过；两者差得多时
                # 要明说，否则用户会问"复核 0.43 怎么融合出来 0.29"。
                if (s.fused_face_smooth is not None and s.recheck_p is not None
                        and abs(s.fused_face_smooth - s.recheck_p) >= 0.05):
                    base += f"，平滑后 {s.fused_face_smooth:.2f}"
            self.fused_sub.setText(base)
        elif s.fused_state == "insufficient":
            self.fused_val.setText("数据不足")
            self.fused_val.setStyleSheet(f"color:{MUTED};")
        else:
            # 还没有任何一票（复核还没出结论）时，融合卡本来是"待监测"。
            # 但整脸生成是"这一帧就成立"的证据，不该被"等复核"拖住——
            # 2026-12-03 真机：判定头已 +8.2 命中，界面却仍显示待监测。
            if (s.generated or {}).get("state") == "suspected":
                _gs = (s.generated or {}).get("score")
                self.fused_val.setText("可疑")
                self.fused_val.setStyleSheet(f"color:{BAD};")
                self.fused_sub.setText(
                    "疑似整脸生成（判定头 "
                    + (f"{float(_gs):+.2f}" if isinstance(_gs, (int, float)) else "命中")
                    + f"），GenD 复核还没出结论"
                )
            else:
                self.fused_val.setText("待监测")
                self.fused_val.setStyleSheet(f"color:{MUTED};")

        # 复核结论变化时记一行，方便事后对着日志复盘"哪一秒重模型改了口"
        if s.recheck_verdict and s.recheck_verdict != self._last_recheck:
            self._last_recheck = s.recheck_verdict
            p_txt = "-" if s.recheck_p is None else f"{s.recheck_p:.2f}"
            sp_txt = ""
            if isinstance(s.recheck_spsl, dict):
                # 频域四特征写在复核日志里：标定集一到就能用同一批日志拟合权重，
                # 不用为了拿证据再跑一遍完整回放。
                parts = [f"{k}={s.recheck_spsl.get(k)}" for k in
                         ("P1_hf_lf", "P2_phase_grad", "P3_checker", "P4_blockiness")
                         if s.recheck_spsl.get(k) is not None]
                if parts:
                    sp_txt = "  spsl " + " ".join(parts)
                z = s.recheck_spsl.get("z") or {}
                if isinstance(z, dict) and z:
                    sp_txt += (f"  z(P1)={z.get('P1_hf_lf')} z(P4)={z.get('P4_blockiness')}")
            self.info(f"复核结论：{s.recheck_verdict}（p={p_txt}，{s.recheck_frames} 帧，"
                      f"{s.recheck_ms:.0f}ms）{sp_txt}")

        if s.alerts > self._last_alerts:
            self._last_alerts = s.alerts
            extra = ""
            if s.degrade_grade >= 1:
                extra = f"\n注意：对方画面{s.degrade_name}，本条结论的可靠性已下调。"
            if s.fused_live == "static":
                # 非实时与"合成"是两件事，别混成一句：一个是画面不是活的，
                # 一个是画面里的内容是假的。混在一起会让用户分不清该重连还是该怀疑。
                self.alert.flash(
                    f"画面静止 {s.static_s:.1f}s：对方画面不是实时采集\n"
                    f"（静态图 / 录像回放 / 冻结帧）。请让对方动一下或有线人确认。"
                )
            else:
                self.alert.flash(f"融合概率 {s.fused_p} · 人脸 {s.face_p} · 音频 {s.audio_p}{extra}\n"
                                 f"请暂停核对对方身份，不要仅凭此结论做判断。")
            self.info(f"[ALERT] 第 {s.alerts} 次触发红色告警")

        if s.note and not s.note.startswith("[MOCK]"):
            self.face_sub.setToolTip(s.note)

    def _fill_evidence(self, s: Snapshot, gd: dict, gl: dict, z: dict) -> None:
        """把五条证据拆成一行一条。

        2026-12-03：原来全挤在"人脸通道"小字里，窗口一窄就被省略号吃掉半句
        （用户截图里 `生成人脸 +7.7 / ≥阈值（阈…` 就是这么没的）。拆行之后
        每条独立成行，命中与否一眼可比。
        """
        def put(key: str, text: str, color: str | None = None) -> None:
            lab = self.ev.get(key)
            if lab is None:
                return
            lab.setText(text)
            lab.setStyleSheet(
                "font-family:Consolas,monospace; font-size:12px; "
                f"color:{color or '#c9d1d9'};"
            )

        # 生成人脸（3 号 判定头）：本机同链路重标后阈值 0.02 附近
        # 先判"轴有没有连上"——没连上时说"未出结论"等于暗示"大概率是真人"，
        # 这是 2号 2026-12-07 明确要避免的"静默失败"（方案 2：让它可见）。
        if s.generated_available is False:
            why = f"：{s.generated_reason}" if s.generated_reason else ""
            put("generated", f"生成轴未连接{why}", WARN)
        elif gd.get("score") is not None:
            sc = float(gd["score"])
            thr = float(gd.get("thr") or 0.0)
            hit = gd.get("state") == "suspected"
            put("generated",
                f"{sc:+.2f}   阈值 {thr:+.2f}   " + ("疑似整脸生成" if hit else "排除"),
                BAD if hit else OK)
        else:
            put("generated", "未出结论", MUTED)

        # GenD 复核
        if s.recheck_p is None:
            put("recheck", f"无结论（{s.recheck_verdict or '等待'}）", MUTED)
        else:
            put("recheck",
                f"{s.recheck_p:.3f}   {s.recheck_verdict or '—'}   "
                f"{s.recheck_frames} 帧 / {s.recheck_ms:.0f}ms",
                self._heat(s.recheck_p))

        # 频域 P1：比会议域真人基线低 2.5σ 以上说明画面被抹平过
        z1 = z.get("P1_hf_lf")
        if isinstance(z1, (int, float)):
            low = float(z1) <= -2.5
            put("spsl",
                f"z(P1) {float(z1):+.2f}σ   " + ("偏低（翻拍/强降噪）" if low else "正常范围"),
                BAD if low else OK)
        else:
            put("spsl", "未采集", MUTED)

        # 色度高频（genlike）
        ch = (gl or {}).get("chan_hf")
        st = (gl or {}).get("state") or "unknown"
        if isinstance(ch, (int, float)):
            put("chan", f"{float(ch):.3f}   {st}", OK if st == "normal" else MUTED)
        else:
            put("chan", "未采集", MUTED)

        # 拍屏（平坦区高频）
        if s.recapture_hfr:
            hit = s.recapture_state == "screen_like"
            put("screen", f"{s.recapture_hfr:.3f}   " + ("疑似拍到屏幕" if hit else "不像拍屏"),
                BAD if hit else OK)
        else:
            put("screen", "未采集", MUTED)

        # 眨眼
        if s.blink_state == "ok":
            put("blink", f"{s.blink_count} 次 / {s.blink_window_s}s", OK)
        elif s.blink_state == "none":
            put("blink", f"{s.blink_window_s}s 未见眨眼（疑似静态图/回放）", BAD)
        elif s.blink_state == "unknown":
            put("blink", "测不到（眼睛被遮或画面过暗）", MUTED)
        else:
            put("blink", "预热中", MUTED)

        # 画面质感（退化档位）
        if s.degrade_grade >= 0:
            name = s.degrade_name or f"档位{s.degrade_grade}"
            put("grade", f"{name}（grade {s.degrade_grade}）",
                OK if s.degrade_grade == 0 else MUTED)
        else:
            put("grade", "未评估", MUTED)

    def _heat(self, p: float | None) -> str:
        if p is None:
            return MUTED
        if p >= 0.8:
            return BAD
        if p >= 0.55:
            return WARN
        return OK

    def _tick_preview(self) -> None:
        pipe = self.engine.pipe if self.engine else None
        video = pipe.video if pipe else None
        if video is None:
            return
        bgr = video.preview()
        if bgr is None:
            return
        rgb = bgr[:, :, ::-1].copy()
        h, w = rgb.shape[:2]
        img = QImage(rgb.data, w, h, 3 * w, QImage.Format_RGB888)
        self.preview.setPixmap(QPixmap.fromImage(img.copy()).scaled(
            self.preview.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def closeEvent(self, event) -> None:  # noqa: N802, ANN001
        self.stop()
        event.accept()


def main() -> int:
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--title", default="", help="预选标题含该子串的窗口（如 腾讯会议）")
    ap.add_argument("--autostart", action="store_true", help="启动即开始监测（打包冒烟测试用）")
    ap.add_argument("--i-consent", action="store_true",
                    help="自动化测试用：跳过授权弹窗并记录同意（人跑界面时不要加这个参数）")
    ap.add_argument("--services", action="store_true",
                    help="顺便拉起整套服务（在一个控制台窗口里），服务已在跑时不动")
    args = ap.parse_args()
    log_path = setup_logging()
    log.info("==== 启动 %s ====", "packaged" if getattr(sys, "frozen", False) else "source")
    log.info("参数 title=%r autostart=%s i_consent=%s services=%s",
             args.title, args.autostart, args.i_consent, args.services)
    svc_msg = ""
    if args.services:
        # 服务没起时界面照样能打开，只是连不上；与其让人对着"未接入"猜，不如自己拉起来。
        from shared.svc_launch import ensure_services

        ok, why = ensure_services(log=lambda m: log.info("[服务] %s", m))
        svc_msg = {
            "already": "服务端已在运行，直接连接。",
            "spawned": "已打开服务窗口：上游要加载 2.4GB 权重，约 60~90 秒就绪；现在点「开始监测」会自动重连，就绪后自己接上。",
        }.get(why, why)
    if args.i_consent and not consent.is_accepted():
        consent.save_accepted({"server": str(get(load_client(), "server.url", "")), "via": "cli"})
        log.info("已按 --i-consent 记录授权：%s", consent.consent_path())

    app = QApplication(sys.argv[:1])
    app.setFont(QFont("Microsoft YaHei UI", 9))
    win = MainWindow(load_client(), prefer_title=args.title, autostart=args.autostart)
    if svc_msg:
        win.info(f"[服务] {svc_msg}")
    win.show()
    log.info("日志文件：%s", log_path)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
