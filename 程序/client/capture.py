"""客户端音视频采集 —— 窗口画面（WGC）与整机回环音频（WASAPI loopback）。

两条线程各自生产数据，通过 `loop.call_soon_threadsafe` 投进有界 asyncio 队列：
队列满时**丢最旧的一帧**。实时检测宁可少一帧，也不能让延迟越积越大——
排队三秒后才弹出的结论，比不弹更糟。

设计约束（都有踩坑记录）：
  - WGC 回调线程要尽可能短：2214x1387 的窗口光拷一份 BGRA 就要 ~55ms，
    所以回调里只做「裁 ROI + 复制到自有内存」，缩放与 JPEG 编码交给工作线程。
  - 窗口静止时 WGC 本来就不产出新帧，这是特性不是 bug；调用方按"上次结果"渲染即可。
  - 回环设备必须选默认扬声器对应的那个端点，否则会静默录到 -180 dBFS 的空白流。
"""

from __future__ import annotations

import os
import threading
import time
import types
from dataclasses import dataclass, field

import cv2
import numpy as np

from client.grade import estimate_grade
from shared.audio_devices import pick_loopback
from shared.protocol import AUDIO_CHUNK_SAMPLES, AUDIO_SR


@dataclass
class CaptureStats:
    video_frames: int = 0
    video_dropped: int = 0
    video_fps: float = 0.0
    # **原始抓帧率**（WGC 交给我们多少帧/秒），与 video_fps（实际处理/发出多少帧）
    # 分开记：真机踩过"0.17fps"其实是画面里没有人脸 → 不发帧，不是抓不动。
    capture_fps: float = 0.0
    audio_chunks: int = 0
    audio_dropped: int = 0
    audio_gated: int = 0
    audio_level_dbfs: float = -180.0
    video_throttled: int = 0
    # 当前 ROI 里最大人脸的短边（像素）：ROI 够大不代表脸够大，这个数决定"能不能判"
    face_px: int = 0
    # 实际上行那块"脸+22% 边距"补丁的短边。只用于日志/排查，**不要拿它当人脸尺寸**：
    # 它比 face_px 大约 1.44 倍，混用会把 91px 的脸报成 131px。
    patch_px: int = 0
    # 人脸在**裁剪图**里的矩形（相对 ROI 左上角）。服务端要按它在脸上算退化，
    # 整块 ROI 里还带着肩膀和背景，背景边缘会把磨皮掩盖掉。
    face_box: tuple[int, int, int, int] | None = None
    # 画面"几乎不动"持续了几秒。AI 图冒充摄像头、截图回放、冻结帧都有一个共同特征：
    # 帧间差接近 0。真人镜头永远有传感器噪声，哪怕人一动不动。
    static_s: float = 0.0
    last_error: str = ""
    device: str = ""
    source: str = ""


@dataclass
class VideoSource:
    """把一个窗口（或整屏）按固定帧率喂成 JPEG 字节流。"""

    hwnd: int | None = None
    fps: float = 12.0
    roi: tuple[int, int, int, int] | None = None
    auto_roi: bool = True
    # 人工框选的归一化框（x, y, w, h，0~1）。给 CLI / 服务端用：窗口尺寸一变，
    # 归一化坐标按比例重算就不会漂（像素框来回拖窗口 6 次会偏 6px，实测）。
    roi_norm: tuple[float, float, float, float] | None = None
    max_width: int = 960
    quality: int = 80
    no_face_frames: int = 8
    throttle_divisor: float = 3.0
    # ROI 最小边长（像素）：宫格布局下一个小格子只有一百来像素，人脸在里面才 30~40px，
    # 送过去模型只会给"看不清"。宁可在检测框外多要一圈背景/肩膀，也别把脸裁成一小块。
    min_roi_px: int = 160
    # 人脸短边低于这个像素就别指望模型给准结论：此时仍然继续传（用户可能只是暂时
    # 坐得远），但界面和服务端都会收到这个数，用来把结论标成"判定不可靠"。
    min_face_px: int = 90
    # "偏小但可用"的上档：90~159 照常检测，只标"仅供参考"，不必让用户以为测不出来。
    tiny_face_px: int = 160
    # 自动定位抽帧：每 N 帧才跑一次人脸检测，其余帧沿用上一次的框。
    # 12fps 下 N=3 = 每 0.25s 更新一次，布局切换/人走动都跟得上；而这是客户端单帧
    # 最贵的一步（YuNet + 运动掩膜约 16ms），every=1 会稳定占掉约 1/5 个核。
    detect_every: int = 3
    # 只传人脸本身（不传人头所在的整块 ROI）。实测同一张 AI 人像：原生 224 送 GenD
    # 得 0.77，经"整块 ROI→384 宽→q75"再放大回 224 只剩 0.23，比真人的 0.20 还低。
    # 关掉它就退回老行为（传整块 ROI），留着是为了能 A/B 复现这个结论。
    face_patch: bool = True
    # 上传前对补丁做 USM 的强度（0 = 关）。见 _grab 里的注释：实测"糊"会被模型
    # 读成"合成"，轻锐化能把真人从 0.69 拉回 0.23 而假样本几乎不变。
    face_sharpen: float = 0.0
    # 锐化闸门：人脸短边 >= 这个值才动手。2026-12-03 的 A/B 里 150/160 两档同分，
    # 取 150 是因为 b04 逐帧人脸只有 159~162px——卡 160 时有 2/12 帧漏掉锐化、停在 0.75
    # 把 EMA 往上拽；150 留 9px 余量。118px 的小脸假样本仍然够不到（不被锐化，证据保住）。
    sharpen_min_face_px: int = 150
    # 本帧是否真的做了锐化（0 = 没做）。逐帧写进 meta.preprocess，
    # 让服务端与评测能分辨"锐化后的分"和"原始分"。
    _sharpen_applied: float = 0.0
    # 锐化统计：只为"为什么 sharpened_frames 是 0"这类问题服务，会话结束时打一行。
    _n_sharp: int = 0
    _n_gate_skip: int = 0
    _gate_min_seen: int = 9999
    # 画面朝向（cv2 旋转码，0=不动）。手机横置/摄像头倒装时，会议窗口里的人会横躺，
    # 补丁再正的脸也过不了模型——这个缓存每 10 秒重投一次票（见 _vote_orientation）。
    _rot_code: int = 0
    _rot_at: float = 0.0
    stats: CaptureStats = field(default_factory=CaptureStats)

    _thread: threading.Thread | None = None
    _stop: threading.Event = field(default_factory=threading.Event)
    _ctrl: object | None = None
    _out: object | None = None          # asyncio.Queue
    _loop: object | None = None
    _work_q: object = field(default_factory=lambda: __import__("queue").Queue(maxsize=2))
    last_bgr: "np.ndarray | None" = None
    last_jpeg: "bytes | None" = None
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _roi_cache: object | None = None
    roi_note: str = ""
    _miss: int = 0
    _throttle: bool = False
    _last_emit: float = 0.0
    _last_dims: tuple[int, int] | None = None
    # 人工框选的归一化坐标（0~1）：窗口反复缩放的唯一无漂移表示
    _roi_norm: tuple[float, float, float, float] | None = None
    _reanchor: bool = False
    _det: object | None = None
    # 静止判定：上一帧的灰度缩略图 + 上一帧时间戳
    _prev_small: object | None = None
    _prev_t: float = 0.0
    # 眨眼（L2 实时性证据）：能量序列 + 最近一次检测到的双眼中心（补丁坐标）
    _blink: object | None = None
    _eyes: object | None = None
    # 最近一次可信人脸框（眼区比值的参照带要用它；没有框时退回绝对能量）
    _blink_face: tuple[float, float, float, float] | None = None
    # 上一帧的 96×96 灰度图，用来估帧间位移（眼框跟随人脸漂移）
    _prev_small: object | None = None
    _eye_due: int = 0
    # 低于这个检测置信度就不算"有脸"，避免把画面明暗抖动数成眨眼
    # 0.85 太严：手机拍显示器的人像帧 YuNet 只给 0.727（2026-12-01 R1 实测），
    # 整段会被判"没有可信脸"而完全不眨眼。踩这条线的是"游戏画面里的像脸区域"
    # （实测会把整屏明暗数成眨眼），那种脸的分数普遍 <0.5，0.65 能挡住。
    blink_min_score: float = 0.65
    # 原始抓帧计数器（每秒结算一次 → stats.capture_fps）
    _cap_n: int = 0
    _cap_t0: float = 0.0

    def preview(self) -> "np.ndarray | None":
        """最近一帧的缩略图（给界面预览用）。返回的是副本，调用方随便改。"""
        with self._lock:
            return None if self.last_bgr is None else self.last_bgr.copy()

    def __post_init__(self) -> None:
        """把构造参数 roi_norm 落到私有字段 _roi_norm。

        2026-12-09 17:35 发现的真 bug：`roi_norm` 只是 dataclass 字段，而所有逻辑
        读的是 `_roi_norm`，两边从未接上。后果是**命令行 --roi / capture_host 的
        rect 一直没生效**（只有界面里点框选走 set_roi 才对），表现就是"我框了，
        它还是自动定位"。
        """
        if self._roi_norm is None and self.roi_norm is not None:
            self._roi_norm = tuple(float(v) for v in self.roi_norm)  # type: ignore[assignment]

    def snapshot_jpeg(self) -> bytes | None:
        """最近一帧人像 ROI 的 JPEG（活体核验复用，不另开一路抓取）。"""
        with self._lock:
            return self.last_jpeg

    def _rescale_roi(self, W: int, H: int) -> None:
        """窗口被拖动缩放后，把 ROI 按比例换算到新尺寸。

        ROI 存的是绝对像素，用户一拉窗口它就会指到肩膀、墙上或者干脆越界。

        这里用**等比缩放 + 居中留边**，而不是宽高各自按比例拉。原因：用户把窗口
        拉宽时，多数会议软件不会把画面横向拉伸，而是保持画面比例、两侧补黑边
        （我们实测的腾讯会议就是这样：窗口 1022x719，视频格还是 158x288）。
        宽高分开缩换算出来的框会横向过宽、越拉越歪；等比缩放加留边偏移才跟得住。
        """
        if self._last_dims is None:
            self._last_dims = (W, H)
            return
        ow, oh = self._last_dims
        if (ow, oh) == (W, H) or ow <= 0 or oh <= 0:
            self._last_dims = (W, H)
            return
        if self.roi:
            if self._roi_norm is not None:
                # 人工框选保留了归一化坐标，直接按比例重算：来回拖窗口也不会漂
                nx, ny, nw, nh = self._roi_norm
                self.roi = self._fit_roi(
                    (int(nx * W), int(ny * H), int(nw * W), int(nh * H)), W, H
                )
            else:
                s = min(W / ow, H / oh)
                ox = (W - ow * s) / 2.0
                oy = (H - oh * s) / 2.0
                x, y, w, h = self.roi
                self.roi = self._fit_roi(
                    (int(ox + x * s), int(oy + y * s), int(w * s), int(h * s)), W, H
                )
            # 按比例挪只是"猜"，会议软件拉窗口时往往是**重排**而不是缩放内容
            # （实测腾讯会议/Tk 靶子都是这样：窗口拉宽，人像原地不动）。
            # 所以尺寸一变就打个标记，下一帧用一次人脸检测把框重新对回人脸上。
            self._reanchor = True
        self._last_dims = (W, H)

    def _reanchor_roi(self, bgr: "np.ndarray", W: int, H: int) -> None:
        """窗口尺寸变化后，把人工框选重新对齐到最近的那张脸上。

        只做一次（由 `_reanchor` 标记触发），失败就保留按比例算出来的位置——
        框可能在墙上，但至少不会越界，用户一眼能看出来然后重新框。
        """
        self._reanchor = False
        if not self.roi or not bgr.size:
            return
        try:
            if self._det is None:
                from client.facedet import FaceDet

                self._det = FaceDet()
            faces = self._det.detect(bgr)
        except Exception:  # noqa: BLE001
            return
        if not faces:
            return
        x, y, w, h = self.roi
        cx, cy = x + w / 2.0, y + h / 2.0
        fx, fy, fw, fh = min(
            faces, key=lambda f: (f[0] + f[2] / 2.0 - cx) ** 2 + (f[1] + f[3] / 2.0 - cy) ** 2
        )[:4]
        # 框至少要把整张脸装进去（脸变大时框跟着长大，别只留半个额头）
        need = int(max(fw, fh) * 1.35)
        w, h = max(w, need), max(h, need)
        fcx, fcy = fx + fw / 2.0, fy + fh / 2.0
        self.roi = self._fit_roi((int(fcx - w / 2), int(fcy - h / 2), w, h), W, H)
        self.roi_note = f"手动框选 {self.roi[2]}x{self.roi[3]}（窗口缩放后已对齐人脸）"

    def _vote_orientation(self, bgr: "np.ndarray") -> "int | None":
        """判断这个窗口的画面是不是横躺/倒装的，返回要施加的 cv2 旋转码（或 None）。

        为什么在**整窗**上投票、而不是逐帧猜补丁（2026-12-02 实测）：
        YuNet 对倒置 180 的脸也会给出形似正立的关键点（眼在框高 43%、连线水平），
        单看一个补丁的几何根本分不出朝向；但把整窗四个朝向都试一遍、再按
        "检出置信度 × 脸框竖向性（w/h<1 更像正立脸）"打分，横躺的窗口会明显输给
        转正后的那一档，而正常窗口在 0 度就赢了——所以只有真横了才会动画面。

        返回 cv2 旋转码：ROTATE_90_CLOCKWISE / ROTATE_90_COUNTERCLOCKWISE / ROTATE_180 / None。
        """
        import cv2

        if bgr is None or bgr.size == 0:
            return None
        if self._det is None:
            # 必须在这里 import：上面那个 import 在 _reanchor_roi 的局部作用域里，
            # 拿不到（2026-12-02 真机就是这么挂的——每帧 NameError，人脸帧一个都发不出去，
            # 界面上却只看到"发帧 0"，像是采集没起来）。
            from client.facedet import FaceDet

            self._det = FaceDet()
        h, w = bgr.shape[:2]
        if w < 64 or h < 64:
            return None
        # 投票用 320 宽的小图：4 次检测 ~8ms，比缩略图丢了脸更划算
        scale = 320.0 / max(1, w)
        small = cv2.resize(bgr, (320, max(32, int(h * scale))))

        def _score(img) -> float:
            try:
                faces = self._det.detect(img, rotations=False)  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                return 0.0
            if not faces:
                return 0.0
            # 只认"够大"的脸：320 宽缩略图上的 6~8px 小框基本都是纹理/文字误检，
            # 拿它当投票依据会把正立的窗口横过来（2026-12-03 真机：靶子窗 870x975
            # 里一张 16px 误检让整窗被转了 90°，随后 ROI 取到废区域、上游回 2102）。
            min_side = max(12.0, 0.05 * img.shape[0])
            big = [f for f in faces if min(f[2], f[3]) >= min_side]
            if not big:
                return 0.0
            x, y, fw, fh, sc = max(big, key=lambda f: f[2] * f[3])
            # 正立脸的框通常比宽高一点（w/h ≈ 0.6~0.95）；横躺的脸框更方或更宽
            ratio = fw / max(1.0, float(fh))
            upright_bonus = 1.0 if 0.5 <= ratio <= 1.05 else 0.6
            return float(sc) * upright_bonus

        base = _score(small)
        best = (base, None)
        for code in (cv2.ROTATE_90_CLOCKWISE, cv2.ROTATE_90_COUNTERCLOCKWISE, cv2.ROTATE_180):
            sc = _score(cv2.rotate(small, code))
            if sc > best[0]:
                best = (sc, code)
        # 必须明显更好才转：0 度已经赢就别折腾画面（转为 0.35 以上差距）
        if best[1] is None or best[0] < max(0.55, base * 1.25):
            return None
        return best[1]

    def _apply_orientation(self, bgr: "np.ndarray") -> "np.ndarray":
        """带缓存的朝向修正：每 10 秒重投一次票，其余帧直接用结果。

        只在"需要转"的时候才付旋转代价；正常窗口这里是个空操作。
        """
        import time as _t

        import cv2

        now = _t.time()
        need_vote = (now - self._rot_at) > 10.0 or self._rot_at == 0.0

        def _as3(ch) -> "np.ndarray":
            """WGC 给的是 BGRA 的 memoryview，cv2 只吃 ndarray，且多余通道要去掉。"""
            arr = np.asarray(ch)
            if arr.ndim == 3 and arr.shape[2] > 3:
                arr = arr[:, :, :3]
            return np.ascontiguousarray(arr)

        if need_vote:
            self._rot_code = self._vote_orientation(_as3(bgr)) or 0
            self._rot_at = now
        if not self._rot_code:
            return bgr
        # 只有真的要转的时候才做拷贝：正常窗口这条路径为零开销
        return cv2.rotate(_as3(bgr), self._rot_code)

    def _tick_blink(self, bgr: "np.ndarray") -> None:
        """一帧一算：刷新眼中心（每 detect_every 帧）+ 喂一次能量。

        两次重检之间用相位相关把眼框/脸框一起平移（见 shared.blink.estimate_shift）：
        手机举着拍会小幅漂移，眼框不动就会采到眉毛/头发，数成假眨眼。
        """
        import cv2

        from shared.blink import BlinkTracker, estimate_shift, eye_energy, shift_eyes

        if self._blink is None:
            self._blink = BlinkTracker()
        gray = bgr if bgr.ndim == 2 else cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        # 96×96 的小图做相位相关：~0.2ms，位移精度够用（再乘回原图尺度）
        small = cv2.resize(gray, (96, 96), interpolation=cv2.INTER_AREA)
        if self._eyes is not None and self._prev_small is not None:
            dx, dy, ok = estimate_shift(self._prev_small, small)
            if ok:
                sy = gray.shape[0] / 96.0
                sx = gray.shape[1] / 96.0
                self._eyes, self._blink_face = shift_eyes(
                    self._eyes, self._blink_face, dx * sx, dy * sy)
        self._prev_small = small

        self._eye_due += 1
        every = max(1, int(self.detect_every))
        if self._eyes is None or self._eye_due >= every:
            self._eye_due = 0
            if self._det is None:
                from client.facedet import FaceDet

                self._det = FaceDet()
            got = self._det.detect_ex(bgr)  # type: ignore[attr-defined]
            # 只要够可信的脸：游戏画面/幻灯片里也会被检测出"像脸"的区域，
            # 拿它的眼中心去算能量，整段画面的明暗变化就会被数成眨眼
            # （实测在一段游戏录像上刷出 49 次/30s）。宁可这一段不算，也不能乱报。
            strong = [d for d in got if float(d.get("score") or 0.0) >= self.blink_min_score]
            if strong:
                big = max(strong, key=lambda d: d["box"][2] * d["box"][3])
                self._eyes = big.get("eyes")
                self._blink_face = tuple(big.get("box") or ())
            else:
                self._eyes = None
                self._blink_face = None
        # 眼区/脸颊的比值（有脸框时）：手抖时分子分母一起变，只有真眨眼会让比值下探。
        # 之前用绝对能量，手机举着拍 30 秒刷出十几次"眨眼"（2026-12-01 用户实测）。
        self._blink.push(eye_energy(gray, self._eyes, self._blink_face))  # type: ignore[attr-defined]

    def _fit_roi(self, roi: tuple[int, int, int, int], W: int, H: int) -> tuple[int, int, int, int]:
        """夹进画面，并把过小的框按中心扩到 min_roi_px。"""
        x, y, w, h = roi
        m = max(8, int(self.min_roi_px))
        if w < m or h < m:
            cx, cy = x + w / 2.0, y + h / 2.0
            w, h = max(w, m), max(h, m)
            x, y = int(cx - w / 2.0), int(cy - h / 2.0)
        x = max(0, min(x, W - 8))
        y = max(0, min(y, H - 8))
        w = max(8, min(w, W - x))
        h = max(8, min(h, H - y))
        return (x, y, w, h)

    def set_roi(self, box: tuple[int, int, int, int] | None, note: str = "手动框选") -> None:
        """锁定/解除人工框选的 ROI。

        人工选择必须能推翻自动定位：自动算法再聪明也会有判错的时候（共享屏幕时
        整块屏幕都在动、两个人同时说话），这时候用户点一下框选比调参数快得多。
        锁定后 `auto_roi` 置 False，自动逻辑不再覆盖。
        """
        if box is None:
            self.roi = None
            self.auto_roi = True
            self.roi_note = ""
            self._roi_norm = None
            return
        x, y, w, h = (int(v) for v in box)
        self.roi = (max(0, x), max(0, y), max(8, w), max(8, h))
        self.auto_roi = False
        self.roi_note = f"{note} {self.roi[2]}x{self.roi[3]}"
        # 记归一化坐标：窗口尺寸一变就按比例重算，比"每帧拿旧像素乘比例"稳得多
        # （后者在反复拉伸窗口时会一点点漂掉，实测 6 个来回就偏 6px）
        if self._last_dims:
            W, H = self._last_dims
            if W > 0 and H > 0:
                self._roi_norm = (
                    self.roi[0] / W,
                    self.roi[1] / H,
                    self.roi[2] / W,
                    self.roi[3] / H,
                )

    # ------------------------------------------------------------------ API

    def start(self, loop, out_queue) -> None:
        self._loop = loop
        self._out = out_queue
        self._stop.clear()
        self._thread = threading.Thread(target=self._capture_thread, daemon=True, name="wgc")
        self._thread.start()
        threading.Thread(target=self._encode_thread, daemon=True, name="jpeg").start()

    def stop(self) -> None:
        # 一行说清锐化到底发生了没有：跑完一次就能答"为什么 sharpened_frames 是 0"。
        # 注意这里必须是 VideoSource.stop()——2026-12-03 我把这行错写进了
        # AudioSource.stop()，退出时直接 AttributeError: 'AudioSource' object has no
        # attribute '_n_sharp'，把收尾流程全打断了。
        try:
            print(f"[sharpen] 本会话 锐化 {self._n_sharp} 帧 / 因脸过小跳过 {self._n_gate_skip} 帧"
                  f"（最小见到 {self._gate_min_seen}px，闸门 {self.sharpen_min_face_px}px）",
                  flush=True)
        except Exception:  # noqa: BLE001
            pass
        self._stop.set()
        ctrl = self._ctrl
        if ctrl is not None:
            try:
                ctrl.stop()
            except Exception:  # noqa: BLE001
                pass
        if self._thread is not None:
            self._thread.join(timeout=1.5)

    # -------------------------------------------------------------- 内部实现

    def _capture_thread(self) -> None:
        try:
            from windows_capture import WindowsCapture

            kwargs = dict(cursor_capture=False, minimum_update_interval=int(1000 / max(self.fps, 0.5)))
            if self.hwnd:
                capture = WindowsCapture(window_hwnd=int(self.hwnd), **kwargs)
            else:
                capture = WindowsCapture(monitor_index=0, **kwargs)
        except Exception as e:  # noqa: BLE001
            self.stats.last_error = f"WGC 初始化失败：{type(e).__name__}: {e}"
            return

        t_prev = 0.0
        n_prev = 0

        last = {"buf": None, "t": 0.0}

        @capture.event
        def on_frame_arrived(frame, capture_control):  # noqa: ANN001, ARG001
            nonlocal t_prev, n_prev
            keepalive = bool(getattr(frame, "keepalive", False))
            try:
                buf = frame.frame_buffer  # BGRA
                if buf is None or buf.size == 0:
                    return
                if not keepalive:
                    # 存一份原始帧：WGC 停止交付时靠它把画面继续喂给流水线
                    last["buf"] = buf.copy()
                    last["t"] = time.perf_counter()
                # 原始抓帧率：**在一切处理之前**记，和"发帧率"分开。
                # 2026-12-03 真机踩过：界面显示 0.17fps，我以为是 WGC 抓不动大窗口，
                # 实际是"画面里没有人脸 → 不发帧"。两个数不分开，现场永远分不清
                # "程序坏了"和"人不在镜头前"。
                # keepalive 复投的帧不是 WGC 真正交付的新帧，不能算进抓帧率
                if not keepalive:
                    self._cap_n += 1
                    _now_cap = time.perf_counter()
                    if self._cap_t0 <= 0:
                        self._cap_t0 = _now_cap
                    elif _now_cap - self._cap_t0 >= 1.0:
                        self.stats.capture_fps = self._cap_n / (_now_cap - self._cap_t0)
                        self._cap_n = 0
                        self._cap_t0 = _now_cap
                # 先按需把画面转正，再算 ROI：旋转必须在最前，否则后面的框、
                # 补丁、眨眼坐标全要跟着换坐标系，一处漏改就全错。
                buf = self._apply_orientation(buf)
                H, W = buf.shape[:2]
                # 窗口尺寸变了（用户拉窗口/切布局）先把 ROI 按比例挪到位
                self._rescale_roi(W, H)
                if self._reanchor:
                    self._reanchor_roi(np.ascontiguousarray(buf[:, :, :3]), W, H)

                # 归一化框一给就等于"人工锁定"：`auto_roi` 默认 True，若不在这里
                # 关掉，下面 `if self.auto_roi:` 会先把 `_roi_norm` 清成 None，
                # 人工框永远轮不到执行——表现是"框了等于没框"，日志仍写"自动定位人像区"。
                # 2026-12-09 17:20：为了单变量复现 BUG-7，加了一个临时开关。
                # SHENYING_LEGACY_AUTO_ROI=1 时跳过这段（= 回到修复前的行为：
                # 归一化框会被下面 `if self.auto_roi:` 清掉，人工框选失效）。
                # 复现完把环境变量去掉即可，代码本身不用再改回去。
                if (os.environ.get("SHENYING_LEGACY_AUTO_ROI") != "1"
                        and self._roi_norm is not None and self.auto_roi and self.roi is None):
                    self.auto_roi = False

                # 人工框选（归一化 0~1）：首帧按当前画面尺寸落成像素框，之后
                # 交给 _rescale_roi 按比例跟随窗口缩放。
                if not self.auto_roi and self.roi is None and self._roi_norm is not None:
                    nx, ny, nw, nh = self._roi_norm
                    self.roi = self._fit_roi(
                        (int(nx * W), int(ny * H), int(nw * W), int(nh * H)), W, H
                    )
                    self.roi_note = f"手动框选 {self.roi[2]}x{self.roi[3]}"

                # 2026-12-09：ROI 模式变化时打一行，现场排障不用猜"我框的框到底生效没"。
                # 只在这个元组变化时打，一帧一行会淹掉日志。
                _roi_sig = (bool(self.auto_roi), self.roi, self._roi_norm)
                if _roi_sig != getattr(self, "_roi_log_sig", None):
                    self._roi_log_sig = _roi_sig
                    print(
                        f"[roi] mode={'auto' if self.auto_roi else 'manual'} "
                        f"roi={self.roi} norm={self._roi_norm}",
                        flush=True,
                    )

                # 自动定位：只要没被人工框选锁住，就一直跟（而不是找到就停）。
                # 停下来的代价很实在：演讲者布局⇄宫格切换后框会一直停在老位置，
                # 而且"画面里到底还有没有人"也失明了，降帧那条退路就永远不会触发。
                if self.auto_roi:
                    if self._roi_cache is None:
                        from client.roi import RoiCache

                        self._roi_cache = RoiCache(every=max(1, int(self.detect_every)))
                    if self._roi_norm is not None:
                        self._roi_norm = None  # 自动模式不用归一化坐标
                    box = self._roi_cache.feed(np.ascontiguousarray(buf[:, :, :3]))
                    if box is not None:
                        self.roi = self._fit_roi(box.as_tuple(), W, H)
                        self.roi_note = f"自动定位人像区 {self.roi[2]}x{self.roi[3]}"
                        if self.roi[2] != box.w or self.roi[3] != box.h:
                            self.roi_note += "（已补到最小尺寸）"
                        self.stats.face_px = int(box.face_px)
                        # 人脸框换算到 ROI 内部坐标（服务端只看到裁剪图）
                        if box.face_box:
                            fx, fy, fw, fh = box.face_box
                            self.stats.face_box = (fx - self.roi[0], fy - self.roi[1], fw, fh)
                        else:
                            self.stats.face_box = None
                        if box.faces and box.face_px and box.face_px < self.tiny_face_px:
                            # 两档提示，和服务端 SMALL_FACE_PX(90) / TINY_FACE_PX(160) 对齐：
                            # <90 明说判不了；90~159 照常检测但标"仅供参考"。
                            self.roi_note += (
                                f"（人脸仅 {box.face_px}px，分辨率过低、判定不可靠）"
                                if box.face_px < self.min_face_px
                                else f"（人脸 {box.face_px}px，偏小、仅供参考）"
                            )
                    if box is not None and box.faces > 0:
                        self._miss = 0
                        self._throttle = False
                    else:
                        # 找不到人脸时整窗直发会飙到 1.5Mbps（对面关摄像头、共享屏幕留白很常见），
                        # 这种画面对检测本来就没价值，连续几帧没脸就降频，别把上行全烧在空房间上。
                        # 注意：定位器在完全没脸时也会返回一个"最大运动块"（box.faces == 0），
                        # 那种框只是让画面不中断用的，不能当成"找到人了"来解除降帧。
                        self._miss += 1
                        if self._miss >= self.no_face_frames and not self._throttle:
                            self._throttle = True
                elif self.roi is not None:
                    self.roi_note = self.roi_note or "人工框选"

                if self.roi:
                    # 人工框选的小框也要过一遍：一来夹进画面，二来补到最小尺寸
                    self.roi = self._fit_roi(self.roi, W, H)
                    bgr = np.ascontiguousarray(buf[self.roi[1]:self.roi[1] + self.roi[3],
                                                  self.roi[0]:self.roi[0] + self.roi[2], :3])
                    # 只传人脸本身，不传"人脸 + 大片肩膀背景"。
                    # 实测（2026-11-29）：同一张 AI 生成人像，原生 224 送 GenD 得 0.77，
                    # 经"整块 ROI → 384 宽 → q75"再把脸放大回 224 只剩 0.23——比真人的 0.20
                    # 还低，判别力被我们自己抹掉了。人脸在 ROI 里只占一半宽度，把周围背景一起
                    # 缩放等于让背景吃掉脸的像素预算；直接裁脸既省字节又保住证据。
                    if self.face_patch and self.stats.face_box:
                        self._sharpen_applied = 0.0   # 每帧重置，别把上一帧的标记留到这一帧
                        fx, fy, fw, fh = self.stats.face_box
                        pad = int(max(fw, fh) * 0.22)
                        x0 = max(0, fx - pad)
                        y0 = max(0, fy - pad)
                        x1 = min(bgr.shape[1], fx + fw + pad)
                        y1 = min(bgr.shape[0], fy + fh + pad)
                        if x1 - x0 >= 64 and y1 - y0 >= 64:
                            bgr = np.ascontiguousarray(bgr[y0:y1, x0:x1])
                            # 人脸框跟着换算到补丁内部，**不能写成 (0,0,w,h)**：
                            # 那等于告诉服务端"整块补丁就是脸"，它会把肩膀和背景一起量进
                            # edge_density，磨皮就被背景硬边缘盖住了。
                            self.stats.face_box = (fx - x0, fy - y0, fw, fh)
                            # 补丁短边单独记，别覆盖 face_px——face_px 是检测器给的
                            # **人脸**短边，服务端拿它查 `_SIZE_BANDS`、界面上写"人脸 xxpx"，
                            # 一旦写成补丁尺寸（约 1.44×）就会把 91px 的脸当 131px 报。
                            self.stats.patch_px = int(min(bgr.shape[1], bgr.shape[0]))
                            if self.face_sharpen > 0:
                                # 闸门 = "人脸够不够大"，不是"够不够糊"（2026-12-03 定档）。
                                # 同批补丁四策略对照（鉴真基线测试\结果\锐化闸门A_B.csv）：
                                #   不锐化    真人中位 0.556 / 假 0.896 / 间隔 0.341
                                #   全开      0.271 / 0.856 / 0.585，但 118px 小脸假样本 0.870→0.505
                                #   脸>=160   **0.318 / 0.870 / 0.552**，小脸假样本不动，b02 0.509→0.325
                                #   grade>=2  0.519 / 0.885 / 0.366 —— b02 只有 12% 帧判重糊，
                                #             闸门根本不开，高分的真人一帧都救不到（这就是换闸门的原因）
                                # 直觉解释：脸小 → 一放大就糊，两者在像素层面几乎等价；
                                # 用尺寸当闸门，既覆盖"真糊"也覆盖"尺寸不够导致的假糊"。
                                _side = int(min(fw, fh))
                                # 闸门 = 尺寸够大 **且** 画面确实糊（2026-12-04 补后半句）。
                                # 只按尺寸开闸会误伤清晰的假脸：同批补丁原样 0.942(ai)
                                # → 锐化 0.8 后 0.889(human)，USM 伪造的高频把合成感抹掉了。
                                # 现在对 grade 0（清晰）不锐化，只救 grade≥1 的糊画面。
                                _grade = estimate_grade(bgr, _side)
                                _too_small = _side < int(self.sharpen_min_face_px)
                                _clear = _grade <= 0
                                if _too_small or _clear:
                                    self._n_gate_skip += 1
                                    self._gate_min_seen = min(self._gate_min_seen, _side)
                                if not _too_small and not _clear:
                                    self._n_sharp += 1
                                    import os as _os
                                    if _os.getenv("SHENYING_DEBUG_SHARPEN"):
                                        import sys as _sys
                                        print(f"[sharpen] face={int(min(fw, fh))}px gate={self.sharpen_min_face_px} "
                                              f"amount={self.face_sharpen}", file=_sys.stderr, flush=True)
                                    blur = cv2.GaussianBlur(bgr, (0, 0), 1.2)
                                    bgr = cv2.addWeighted(bgr, 1.0 + self.face_sharpen,
                                                          blur, -self.face_sharpen, 0)
                                    # 记下"这一帧真的锐化了"，后面写进 meta.preprocess。
                                    # 锐化改的是输入分布，锐化分与原始分不可比，评测必须能分栏。
                                    self._sharpen_applied = float(self.face_sharpen)
                                    self.stats.last_error = ""  # 成功一次就清掉旧错
                else:
                    bgr = np.ascontiguousarray(buf[:, :, :3])

                # 眨眼：在抓帧线程里算（服务端只收到裁好的补丁，没有关键点）。
                # 每 detect_every 帧重新找一次眼中心，其余帧沿用——眼睛在一张脸上不会瞬移，
                # 而每帧都跑一次 YuNet 会让客户端 CPU 从 3% 涨到 8%（刚为省电降下来）。
                try:
                    self._tick_blink(bgr)
                except Exception as e:  # noqa: BLE001
                    # 只在第一次报，别把日志刷满；眨眼是提示项，坏了也不该拖垮抓帧
                    if not getattr(self, "_blink_err", False):
                        self._blink_err = True
                        self.stats.last_error = f"眨眼计算失败：{type(e).__name__}: {e}"

                # 队列满 = 编码跟不上，丢旧帧，保住实时性
                # 锐化标记必须跟着帧一起进队列：它是"这一帧"的属性，写在 self 上会被
                # 下一帧的重置覆盖（2026-12-03 真机实测 sharpened_frames 恒为 0，
                # 就是因为编码线程读的是实例属性、抓帧线程已经把它清成 0 了）。
                item = (bgr, float(self._sharpen_applied))
                try:
                    self._work_q.put_nowait(item)
                except Exception:  # noqa: BLE001
                    self.stats.video_dropped += 1
                    try:
                        self._work_q.get_nowait()
                        self._work_q.put_nowait(item)
                    except Exception:  # noqa: BLE001
                        pass

                self.stats.video_frames += 1
                now = time.perf_counter()
                if t_prev and now - t_prev >= 1.0:
                    self.stats.video_fps = (self.stats.video_frames - n_prev) / (now - t_prev)
                    t_prev, n_prev = now, self.stats.video_frames
                elif not t_prev:
                    t_prev = now
                    n_prev = self.stats.video_frames
                head = self.roi_note or f"{buf.shape[1]}x{buf.shape[0]}"
                self.stats.source = head + (" · 未找到人像，已降帧" if self._throttle else "")
            except Exception as e:  # noqa: BLE001
                self.stats.last_error = f"帧处理异常：{type(e).__name__}: {e}"

        def _feed_keepalive() -> None:
            """WGC 只在画面变化时交付新帧；静态画面（暂停的视频、静止的投屏）
            只来 1 帧，之后人脸明明还在，复核却一条都拿不到 —— 现场表现为
            「采集中 / 证据不足 / 无结论」。这里超过 0.7 秒没新帧就把上一帧
            原样再走一遍处理（打 keepalive 标记，不计抓帧率）。"""
            while not self._stop.is_set():
                time.sleep(0.25)
                buf = last["buf"]
                if buf is None or time.perf_counter() - last["t"] < 0.7:
                    continue
                try:
                    on_frame_arrived(
                        types.SimpleNamespace(frame_buffer=buf, keepalive=True), None)
                except Exception:  # noqa: BLE001
                    pass

        threading.Thread(target=_feed_keepalive, daemon=True,
                         name="cap-keepalive").start()

        @capture.event
        def on_closed():  # noqa: ANN202
            self.stats.last_error = self.stats.last_error or "窗口已关闭（或被系统回收）"
            self._stop.set()

        try:
            self._ctrl = capture.start_free_threaded()
            while not self._stop.is_set():
                time.sleep(0.1)
        except Exception as e:  # noqa: BLE001
            self.stats.last_error = f"WGC 启动失败：{type(e).__name__}: {e}"
        finally:
            try:
                if self._ctrl is not None:
                    self._ctrl.stop()
            except Exception:  # noqa: BLE001
                pass

    def _encode_thread(self) -> None:
        """缩放 + JPEG 编码。放在独立线程，避免塞住 WGC 回调。"""
        import cv2

        while not self._stop.is_set():
            try:
                bgr = self._work_q.get(timeout=0.2)
            except Exception:  # noqa: BLE001
                continue
            # 队列里现在放的是 (帧, 这一帧的锐化强度)；兼容老的裸数组写法。
            if isinstance(bgr, tuple) and len(bgr) == 2 and not isinstance(bgr[0], (int, float)):
                bgr, frame_sharpen = bgr
            else:
                frame_sharpen = 0.0
            try:
                # 降帧只在编码线程做：WGC 的帧率是启动时定死的，改它要重建 capture，
                # 而丢弃未编码的帧几乎不花钱，效果一样。
                if self._throttle:
                    target = max(self.fps / max(self.throttle_divisor, 1.0), 0.2)
                    now = time.perf_counter()
                    if now - self._last_emit < 1.0 / target:
                        self.stats.video_throttled += 1
                        continue
                    self._last_emit = now
                h, w = bgr.shape[:2]
                # 静止检测：64x64 灰度缩略图逐帧比。AI 图冒充摄像头 / 截图回放 /
                # 冻结帧的帧间差接近 0，而真人镜头哪怕人不动也有传感器噪声在跳。
                # 放在缩放之前量（缩放本身会磨掉噪声，两帧都被磨成一样就没法区分了）。
                try:
                    small = cv2.resize(cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY), (64, 64),
                                       interpolation=cv2.INTER_AREA)
                    now_s = time.perf_counter()
                    if self._prev_small is not None:
                        diff = float(np.mean(cv2.absdiff(small, self._prev_small)))
                        dt = max(1e-3, now_s - self._prev_t)
                        if diff < 0.35:
                            self.stats.static_s += dt
                        elif diff > 0.8:
                            self.stats.static_s = 0.0
                        else:
                            self.stats.static_s = max(0.0, self.stats.static_s - dt)
                    self._prev_small = small
                    self._prev_t = now_s
                except Exception:  # noqa: BLE001
                    pass
                face_box = self.stats.face_box
                # 缩放上限：默认 max_width，但人脸偏小时放宽——ROI 裁得刚好、脸却
                # 被这一刀缩到上游认不出（实测 596 宽的裁图缩到 384，脸从 178px
                # 掉到 115px，上游连回 2102「未检测到人脸/tiny」，页面一路「证据不足」）。
                # 上限 768 是带宽与检测率的折中，uplink_mbps 还是那道软闸。
                limit = int(self.max_width)
                face_px_src = int(self.stats.face_px or 0)
                if face_px_src and face_px_src < self.tiny_face_px:
                    need = int(round(w * (self.tiny_face_px / float(face_px_src))))
                    limit = max(limit, min(768, need))
                if w > limit:
                    scale = limit / float(w)
                    bgr = cv2.resize(bgr, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
                    if face_box:  # 跟着一起缩，否则服务端会在错的位置裁
                        face_box = tuple(int(round(v * scale)) for v in face_box)  # type: ignore[assignment]
                    if face_px_src:  # 元信息里的 face_px 必须描述「发出去的这张图」
                        self.stats.face_px = int(round(face_px_src * scale))
                with self._lock:
                    self.last_bgr = cv2.resize(bgr, (320, int(320 * bgr.shape[0] / max(bgr.shape[1], 1))),
                                               interpolation=cv2.INTER_AREA)
                ok, enc = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), int(self.quality)])
                if not ok:
                    continue
                data = enc.tobytes()
                # 活体核验要复用同一批人脸帧（上游每段要 ≥8 帧）。这里留一份最近编码结果，
                # 免得为了活体再开一路 WGC——两路抓同一个窗口会互相抢帧。
                with self._lock:
                    self.last_jpeg = data
                self._last_emit = time.perf_counter()
                # 帧级元信息跟着 payload 一起走：人脸像素尺寸每帧都可能变，写死在
                # CONFIG 里没意义，而服务端需要它来判断"这一分可不可信"。
                blink = None
                try:
                    if self._blink is not None:
                        blink = self._blink.state()  # type: ignore[attr-defined]
                except Exception:  # noqa: BLE001
                    blink = None
                self._push((data, {
                    # 这一帧上传前有没有被锐化。锐化是改输入分布、分数与原始分不可比，
                    # 所以必须逐帧告诉服务端（隔壁 2026-12-01 明确要求 preprocess 标记）。
                    "preprocess": ({"sharpen": round(float(frame_sharpen), 3)}
                                   if frame_sharpen else None),
                    "w": int(bgr.shape[1]),
                    "h": int(bgr.shape[0]),
                    "face_px": int(self.stats.face_px),
                    "patch_px": int(self.stats.patch_px),
                    "face_box": list(face_box) if face_box else None,
                    "static_s": round(float(self.stats.static_s), 2),
                    "blink": blink,
                }))
            except Exception as e:  # noqa: BLE001
                self.stats.last_error = f"编码异常：{type(e).__name__}: {e}"

    def _push(self, data) -> None:
        """data 可以是 bytes（音频），也可以是 (bytes, meta_dict)（视频）。"""
        loop, out = self._loop, self._out
        if loop is None or out is None:
            return

        def _put() -> None:
            if out.full():
                try:
                    out.get_nowait()
                except Exception:  # noqa: BLE001
                    pass
            try:
                out.put_nowait(data)
            except Exception:  # noqa: BLE001
                pass

        try:
            loop.call_soon_threadsafe(_put)
        except RuntimeError:
            pass  # 事件循环已关闭（程序退出中）


@dataclass
class AudioSource:
    """整机回环音频 → 16kHz 单声道 PCM16 分片（带静音门控）。

    门控存在的理由：16kHz 单声道 PCM16 是恒定 256kbps，一场 1 小时的会议要
    115MB 上行，而其中大半是没人说话的静音。静音段只在 keepalive 间隔发一包，
    流量能掉到 1/4 左右。

    门控的三个参数都不是随便取的：
      - `silence_dbfs` 默认 -55：腾讯会议里对方音量常常只有 -58 dBFS，
        用教科书默认的 -40 会把正常说话当静音切掉。
      - `hangover_ms` 收尾：说话结束到判定静音之间的灰色地带继续发，
        否则"最后一个字"会被切成半截，而这半截里有检测要用的尾音特征。
      - `keepalive_ms`：完全静音时也要发心跳包，让服务端知道音频链路没断，
        而不是把它当成"客户端挂了"。
    """

    device_hint: str = ""
    stats: CaptureStats = field(default_factory=CaptureStats)
    gate: bool = True
    silence_dbfs: float = -55.0
    hangover_ms: int = 400
    keepalive_ms: int = 1000

    _thread: threading.Thread | None = None
    _stop: threading.Event = field(default_factory=threading.Event)
    _out: object | None = None
    _loop: object | None = None
    _speech_until: float = 0.0
    _last_sent: float = 0.0

    def start(self, loop, out_queue) -> None:
        self._loop = loop
        self._out = out_queue
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="loopback")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.5)

    def _should_send(self, dbfs: float, now: float) -> bool:
        """静音段跳过的判定；返回 True 表示这一包要发出去。"""
        if not self.gate:
            return True
        voiced = dbfs > self.silence_dbfs
        if voiced:
            self._speech_until = now + self.hangover_ms / 1000.0
            return True
        if now < self._speech_until:
            return True
        return (now - self._last_sent) * 1000.0 >= self.keepalive_ms

    def _run(self) -> None:
        try:
            import soundcard as sc

            pick = pick_loopback(self.device_hint)
            if pick.device is None:
                self.stats.last_error = pick.note or "没有回环设备"
                return
            dev = pick.device
            self.stats.device = dev.name
            self.stats.source = pick.note

            with dev.recorder(samplerate=AUDIO_SR, channels=2) as rec:
                while not self._stop.is_set():
                    buf = rec.record(numframes=AUDIO_CHUNK_SAMPLES)
                    if buf is None or len(buf) == 0:
                        continue
                    mono = buf.mean(axis=1) if getattr(buf, "ndim", 1) > 1 else buf
                    rms = float(np.sqrt(np.mean(np.square(mono))) + 1e-12)
                    dbfs = round(20 * np.log10(rms), 1)
                    self.stats.audio_level_dbfs = dbfs
                    now = time.monotonic()
                    if not self._should_send(dbfs, now):
                        self.stats.audio_gated += 1
                        continue
                    self._last_sent = now
                    pcm = (np.clip(mono, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
                    self.stats.audio_chunks += 1
                    self._push(pcm)
        except Exception as e:  # noqa: BLE001
            self.stats.last_error = f"音频采集失败：{type(e).__name__}: {e}"

    def _push(self, pcm: bytes) -> None:
        loop, out = self._loop, self._out
        if loop is None or out is None:
            return

        def _put() -> None:
            if out.full():
                try:
                    out.get_nowait()
                    self.stats.audio_dropped += 1
                except Exception:  # noqa: BLE001
                    pass
            try:
                out.put_nowait(pcm)
            except Exception:  # noqa: BLE001
                pass

        try:
            loop.call_soon_threadsafe(_put)
        except RuntimeError:
            pass
