"""采集 → 链路 → 回调 的装配层。

界面和命令行都只依赖这一个类，避免出现"GUI 里一套抓取逻辑、调试脚本里另一套"——
两份实现迟早会分叉，然后调试脚本跑得好好的，exe 里就是不行。
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Callable

from client.capture import AudioSource, CaptureStats, VideoSource
from client.wsclient import LinkStats, ServerLink
from shared.config import get


@dataclass
class Snapshot:
    """给界面用的一帧状态。UI 只读这个，不碰采集对象。"""

    t: float = 0.0
    video_fps: float = 0.0
    # 原始抓帧率（WGC 交付速率）。与 video_fps 分开放：0.2fps 可能是"抓不动"，
    # 也可能是"画面里没人脸所以不发帧"，只有两个数一起看才分得清。
    capture_fps: float = 0.0
    video_src: str = ""
    audio_dbfs: float = -180.0
    audio_device: str = ""
    audio_gated: int = 0
    bytes_out: int = 0
    face_sent: int = 0
    replies: int = 0
    rtt_ms: float = 0.0
    face_p: float | None = None
    audio_p: float | None = None
    fused_p: float | None = None
    fused_level: str = ""
    fused_state: str = ""
    # 服务端判的"实时性"：live | static（画面静止，非实时采集）
    fused_live: str = ""
    # 这一轮真正参与加权的通道（服务端 basis）；音频低置信被排除时只剩 face
    fused_basis: list[str] = field(default_factory=list)
    audio_weak: bool = False
    audio_evidence: dict | None = None
    # 服务端真正送进融合的人脸分（批内 p75 + 跨批中位数），用于解释融合分与复核分的差
    fused_face_smooth: float | None = None
    fused_face_hist_n: int = 0
    # 服务端当前生效的高危门槛（fused.enter_p）。界面解释"为什么这分数没告警"要用它，
    # 不能写死——曾写 0.80 而代码是 0.70，现场自相矛盾。
    enter_p: float | None = None
    # 整脸生成证据命中时的判定头分数（服务端 generated_alert）；None 表示没命中。
    # 方案 A（2026-12-03 用户拍板）：命中即把融合抬到「可疑」，界面要能说清"为什么突然可疑"。
    fused_generated_alert: float | None = None
    # 整脸生成轴有没有加载成功（fused.generated_available）。False 时界面显示第三态
    # 「生成轴未连接」，而不是让用户以为"没命中=大概率是真人"。
    generated_available: bool | None = None
    generated_reason: str = ""
    # 对端画面退化档位：0 清晰 / 1 轻微平滑 / 2 明显磨皮或降噪；-1 表示还没收到
    degrade_grade: int = -1
    degrade_name: str = ""
    # 人脸短边像素（客户端量、服务端回显）：太小就别把分数当结论看
    face_px: int = 0
    small_face: bool = False
    # "ok" / "small"(90~159px，偏小但可用) / "too_small"(<90px，判定不可靠)
    face_tier: str = ""
    # 眨眼（L2 实时性证据）：最近 30 秒数到几次，state ∈ warming/ok/none
    blink_count: int = 0
    blink_state: str = ""
    blink_window_s: int = 30
    # 拍屏证据：脸颊平坦区高频占比（原始分辨率算，缩放会抹掉摩尔纹）
    recapture_state: str = ""
    recapture_hfr: float = 0.0
    # 整脸生成证据（3 号 的判定头，dry-run 期间只显示分数、不改任何判定）
    generated: dict | None = None
    static_s: float = 0.0
    # 复核器（重模型）的第二意见：每 2s 一次，比逐帧分数慢但更稳
    recheck_p: float | None = None
    recheck_verdict: str = ""
    recheck_frames: int = 0
    recheck_ms: float = 0.0
    recheck_age_s: float = 0.0
    recheck_spsl: dict | None = None
    # 「整脸生成」频域轴（chan_hf/P1/lap_var）的判定：只提示，不进分数
    gen_like: dict | None = None
    # 活体：一次性准入闸的结果。none/running/passed/failed
    liveness_status: str = "none"
    liveness_passed: bool | None = None
    liveness_actions: str = ""
    liveness_next: int = 0
    liveness_note: str = ""
    # 上游把"这一段没做到"当成可重做的引导（2103 + retry），不是终局失败。
    # 界面要能把这句话原样显示出来，并允许重做同一步。
    liveness_retry: bool = False
    liveness_msg: str = ""
    # 回包序号：用来判断"这是一条新回包"，不能拿消息文本判重——
    # 连续两次同样没做到时，文本完全一样（都是 code=2103 未检测到…），
    # 按文本去重会让界面卡在"等结论…"不动（2026-11-29 真机踩到）。
    liveness_seq: int = -1
    note: str = ""
    connected: bool = False
    alerts: int = 0


class Pipeline:
    def __init__(
        self,
        cfg: dict,
        hwnd: int | None,
        *,
        on_hello: Callable[[dict], None] | None = None,
        on_score: Callable[[dict], None] | None = None,
        on_snapshot: Callable[[Snapshot], None] | None = None,
        on_liveness: Callable[[dict], None] | None = None,
    ) -> None:
        self.cfg = cfg
        self.hwnd = hwnd
        self._on_hello = on_hello
        self._on_score = on_score
        self._on_snapshot = on_snapshot
        self._on_liveness = on_liveness

        self.video_q: asyncio.Queue = asyncio.Queue(maxsize=4)
        self.audio_q: asyncio.Queue = asyncio.Queue(maxsize=8)
        self.video: VideoSource | None = None
        self.audio: AudioSource | None = None
        self.link: ServerLink | None = None
        # 活体默认取会议窗口（远端参会人）的画面；本机摄像头只是"自检/演示"备选，
        # 用 capture.liveness_source="selfcam" 才切过去。
        self.liveness_source = str(get(self.cfg, "capture.liveness_source", "meeting"))
        self._liveness_det = None
        self.selfcam = None
        if bool(get(self.cfg, "capture.liveness_selfcam", True)):
            from .selfcam import SelfCam

            self.selfcam = SelfCam(index=int(get(self.cfg, "capture.selfcam_index", 0)))
        self.stop = asyncio.Event()
        self.snap = Snapshot()
        self.t0 = time.perf_counter()

    # ------------------------------------------------------------------ 构建

    def build(self) -> None:
        roi = get(self.cfg, "capture.roi")
        roi_t = tuple(int(v) for v in roi) if roi else None
        fps = float(get(self.cfg, "capture.fps", 12))
        max_w = int(get(self.cfg, "capture.max_width", 960))

        self.video = VideoSource(
            hwnd=self.hwnd,
            fps=fps,
            roi=roi_t,  # type: ignore[arg-type]
            max_width=max_w,
            quality=int(get(self.cfg, "capture.jpeg_quality", 80)),
            no_face_frames=int(get(self.cfg, "capture.no_face_frames", 8)),
            face_patch=bool(get(self.cfg, "capture.face_patch", True)),
            face_sharpen=float(get(self.cfg, "capture.face_sharpen", 0.0)),
            # 闸门高度也要从配置走：写死在类里会让 yaml 里那行变成装饰品
            # （2026-12-03 我就是这么踩的——把 yaml 改成 60px 测试，代码仍按 160 走，白测一轮）。
            sharpen_min_face_px=int(get(self.cfg, "capture.sharpen_min_face_px", 160)),
            throttle_divisor=float(get(self.cfg, "capture.throttle_divisor", 3.0)),
            min_roi_px=int(get(self.cfg, "capture.min_roi_px", 160)),
            min_face_px=int(get(self.cfg, "capture.min_face_px", 90)),
            tiny_face_px=int(get(self.cfg, "capture.tiny_face_px", 160)),
            detect_every=int(get(self.cfg, "capture.detect_every", 3)),
        )
        if str(get(self.cfg, "audio.backend", "loopback")).lower() != "none":
            self.audio = AudioSource(
                device_hint=str(get(self.cfg, "audio.device", "") or ""),
                gate=bool(get(self.cfg, "audio.vad_gate", True)),
                silence_dbfs=float(get(self.cfg, "audio.silence_dbfs", -55.0)),
                hangover_ms=int(get(self.cfg, "audio.hangover_ms", 400)),
                keepalive_ms=int(get(self.cfg, "audio.keepalive_ms", 1000)),
            )

        self.link = ServerLink(
            str(get(self.cfg, "server.url", "ws://127.0.0.1:8000/ws/session")),
            str(get(self.cfg, "server.token", "") or ""),
            fps=fps,
            roi=roi_t,  # type: ignore[arg-type]
            max_width=max_w,
            on_hello=self._hello,
            on_score=self._score,
            on_liveness=self._liveness,
        )

    # ------------------------------------------------------------------ 活体

    def start_liveness(self) -> bool:
        """由界面按钮触发：发起一次性挑战。返回是否投递成功（不是是否通过）。"""
        if not self.link:
            return False
        return self.link.post_liveness({"op": "start"})

    def send_liveness_segment(self, index: int, action: str, frames: list[str]) -> bool:
        if not self.link:
            return False
        return self.link.post_liveness(
            {"op": "segment", "index": int(index), "action": action}, frames
        )

    def cancel_liveness(self) -> bool:
        if not self.link:
            return False
        return self.link.post_liveness({"op": "cancel"})

    def liveness_snapshot(self) -> bytes | None:
        """活体用的一帧 JPEG。

        默认取**会议窗口**（远端参会人）的画面：活体核验的对象是被监测的那个人，
        本机用户负责提示对方"现在张嘴 / 转头"，所以采集必须是对方那条视频。
        `capture.liveness_source = "selfcam"` 时才改用本机摄像头（自检/演示用）。
        """
        if self.liveness_source == "selfcam" and self.selfcam is not None:
            jpeg = self.selfcam.grab_jpeg()
            if jpeg:
                return jpeg
        if self.video is not None:
            jpeg = self.video.snapshot_jpeg()
            if jpeg:
                return self._liveness_face_crop(jpeg)
        if self.selfcam is not None:
            return self.selfcam.grab_jpeg()
        return None

    def _liveness_face_crop(self, jpeg: bytes) -> bytes:
        """把 ROI 里的人脸裁出来并放大到 320px 再上传。

        为什么不在上行原图上直接送：会议视频里人脸只占 ROI 的 1/3，经 384 宽管线后
        只剩 80~110px，上游张嘴/转头检测在这个尺寸上很不稳（实测同一人不同次结果相反）。
        活性判定只看人脸，放大它不额外损失信息，却把可用分辨率抬了一倍。
        裁不到脸就原样返回——宁可让上游说"没看到脸"，也不要在本地悄悄丢帧。
        """
        try:
            import cv2
            import numpy as np

            from .facedet import FaceDet

            if self._liveness_det is None:
                self._liveness_det = FaceDet()
            img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
            if img is None:
                return jpeg
            # 先把画面转正再裁：会议里对方的摄像头经常是侧装的（实测 90°），
            # 侧着的人脸 106 点关键点会算歪，动作判定必然失败。
            # 这里逐个朝向试检，挑"检出脸、且置信度×面积最大"的那个朝向。
            best = None
            for rot in (None, cv2.ROTATE_90_CLOCKWISE, cv2.ROTATE_90_COUNTERCLOCKWISE, cv2.ROTATE_180):
                cand_img = img if rot is None else cv2.rotate(img, rot)
                faces = FaceDet().detect(cand_img)
                if not faces:
                    continue
                x, y, w, h, sc = max(faces, key=lambda f: f[4] * f[2] * f[3])
                key = sc * w * h
                if best is None or key > best[0]:
                    best = (key, cand_img, (x, y, w, h))
            if best is None:
                return jpeg
            _, upright, (x, y, w, h) = best
            img = upright
            st = int(max(w, h) * 0.6)          # 脸周围留 60% 边距（含下巴与额头）
            cx, cy = x + w // 2, y + h // 2
            x0, y0 = max(0, cx - w // 2 - st), max(0, cy - h // 2 - st)
            x1, y1 = min(img.shape[1], cx + w // 2 + st), min(img.shape[0], cy + h // 2 + st)
            crop = img[y0:y1, x0:x1]
            if crop.size == 0:
                return jpeg
            side = max(crop.shape[:2])
            canvas = np.zeros((side, side, 3), np.uint8)
            oy = (side - crop.shape[0]) // 2
            ox = (side - crop.shape[1]) // 2
            canvas[oy:oy + crop.shape[0], ox:ox + crop.shape[1]] = crop
            out = cv2.resize(canvas, (320, 320), interpolation=cv2.INTER_CUBIC)
            ok, buf = cv2.imencode(".jpg", out, [int(cv2.IMWRITE_JPEG_QUALITY), 90])
            return buf.tobytes() if ok else jpeg
        except Exception:  # noqa: BLE001
            return jpeg

    def selfcam_status(self) -> str:
        if self.selfcam is None:
            return "未启用"
        return self.selfcam.reason

    # ------------------------------------------------------------------ 运行

    async def run(self, seconds: float = 0.0) -> None:
        self.build()
        loop = asyncio.get_running_loop()
        assert self.video and self.link
        self.video.start(loop, self.video_q)
        if self.audio:
            self.audio.start(loop, self.audio_q)

        link_task = asyncio.create_task(self.link.run(self.video_q, self.audio_q, self.stop))
        try:
            await self._tick(seconds)
        finally:
            self.stop.set()
            link_task.cancel()
            await asyncio.gather(link_task, return_exceptions=True)
            self.video.stop()
            if self.audio:
                self.audio.stop()

    async def _tick(self, seconds: float) -> None:
        while not self.stop.is_set():
            await asyncio.sleep(0.5)
            self._emit()
            if seconds and time.perf_counter() - self.t0 >= seconds:
                self.stop.set()
                return

    # ------------------------------------------------------------------ 回调

    def _hello(self, hello: dict) -> None:
        if self._on_hello:
            self._on_hello(hello)

    def _score(self, obj: dict) -> None:
        face = obj.get("face") or {}
        audio = obj.get("audio") or {}
        fused = obj.get("fused") or {}

        if face.get("p_fake") is not None or face.get("note"):
            self.snap.face_p = face.get("p_fake")
            self.snap.note = str(face.get("note") or "")
        q = face.get("quality")
        if isinstance(q, dict):
            # 服务端量出来的退化档位，直接搬给界面；没有就是没量到（别默认成"清晰"）
            self.snap.degrade_grade = int(q.get("grade", -1))
            self.snap.degrade_name = str(q.get("name") or "")
            self.snap.face_px = int(q.get("face_px") or 0)
            self.snap.small_face = bool(q.get("small_face"))
            self.snap.face_tier = str(q.get("face_tier") or "")
        live = face.get("live")
        if isinstance(live, dict):
            self.snap.blink_count = int(live.get("count") or 0)
            self.snap.blink_state = str(live.get("state") or "")
            self.snap.blink_window_s = int(live.get("window_s") or 30)
        recap = face.get("recapture")
        if isinstance(recap, dict):
            self.snap.recapture_state = str(recap.get("state") or "")
            self.snap.recapture_hfr = float(recap.get("hfr") or 0.0)
        gen = face.get("generated")
        if isinstance(gen, dict):
            self.snap.generated = gen
        if audio.get("p_fake") is not None:
            self.snap.audio_p = audio.get("p_fake")
            self.snap.audio_evidence = audio.get("evidence")
        # 人脸帧与音频帧的回包交替到达，融合结果只在"有判定"时更新，避免界面闪烁
        if fused.get("state") and fused.get("state") != "insufficient":
            self.snap.fused_p = fused.get("ema") if fused.get("ema") is not None else fused.get("p")
            self.snap.fused_level = str(fused.get("level") or "")
            self.snap.fused_state = str(fused.get("state") or "")
            # 非实时判决是独立的一条轴：分数可以低，画面却原地不动
            self.snap.fused_live = str(fused.get("live") or "")
            # basis/audio_weak 决定界面写"单模态"还是"双模态"：音频被判低置信
            # 排除时它根本没进公式，不能算双模态
            basis = fused.get("basis")
            self.snap.fused_basis = [str(b) for b in basis] if isinstance(basis, list) else []
            self.snap.audio_weak = bool(fused.get("audio_weak"))
            # 服务端实际进融合的人脸分（批内 p75 → 跨批中位数）。界面拿它解释
            # "复核 0.43、融合 0.29"之间的差。
            fs = fused.get("face_smooth")
            self.snap.fused_face_smooth = float(fs) if isinstance(fs, (int, float)) else None
            # 融合分是 EMA（带记忆）。界面上"人脸 0.28 / 融合 0.58"看着像算错，
            # 其实是前几批更高——把窗口里有几批带出来，用户自己能对上账。
            self.snap.fused_face_hist_n = int(fused.get("face_hist_n") or 0)
            # 门槛由服务端下发，界面不再写死数字（曾写 0.80 而代码是 0.70）
            ep = fused.get("enter_p")
            self.snap.enter_p = float(ep) if isinstance(ep, (int, float)) else None
            # 整脸生成轴命中（方案 A）：界面要把"为什么可疑"写出来，否则用户只看到
            # 结论从"正常"跳到"可疑"，会以为是模型抽风。
            ga = fused.get("generated_alert")
            if isinstance(ga, dict):
                gs = ga.get("score")
                self.snap.fused_generated_alert = float(gs) if isinstance(gs, (int, float)) else 0.0
            else:
                self.snap.fused_generated_alert = None
        # 整脸生成轴的可用性（服务端 fused.generated_available）：与"有没有命中"是两件事。
        # 缺这个字段 = 旧服务端，保持 None（界面不显示第三态，别误报"未连接"）。
        if "generated_available" in fused:
            self.snap.generated_available = bool(fused.get("generated_available"))
            self.snap.generated_reason = str(fused.get("generated_reason") or "")
        if fused.get("state") == "gated":
            self.snap.alerts += 1
        rc = obj.get("recheck")
        if isinstance(rc, dict):
            # 复核结果每 2s 才更新一次，比逐帧分数慢：界面要显示"这是几秒前的结论"，
            # 否则用户会把 5 秒前的复核当成此刻的判断
            self.snap.recheck_p = rc.get("p_fake")
            self.snap.recheck_verdict = str(rc.get("verdict") or "")
            self.snap.recheck_frames = int(rc.get("frames") or 0)
            self.snap.recheck_ms = float(rc.get("latency_ms") or 0.0)
            self.snap.recheck_age_s = float(rc.get("age_s") or 0.0)
            # 频域四特征（只记录、不参与打分）：给界面日志和复盘用
            sp = rc.get("spsl")
            self.snap.recheck_spsl = sp if isinstance(sp, dict) else None
            # 「整脸生成」提示（chan_hf / P1 / lap_var）：同样只提示、不进分数
            gl = rc.get("gen_like")
            self.snap.gen_like = gl if isinstance(gl, dict) else None
        if self._on_score:
            self._on_score(obj)

    def _liveness(self, obj: dict) -> None:
        """活体一次性核验的回包：只更新状态，不参与融合计分。"""
        self.snap.liveness_status = str(obj.get("status") or "none")
        self.snap.liveness_passed = obj.get("passed")
        actions = obj.get("actions")
        if isinstance(actions, list):
            self.snap.liveness_actions = ",".join(str(a) for a in actions)
        nxt = obj.get("next_idx", obj.get("next_index"))
        if isinstance(nxt, int):
            self.snap.liveness_next = nxt
        self.snap.liveness_note = str(obj.get("reason") or obj.get("error") or "")
        self.snap.liveness_retry = bool(obj.get("retry"))
        self.snap.liveness_msg = str(obj.get("msg") or obj.get("reason") or "")
        seq = obj.get("seq")
        if isinstance(seq, int):
            self.snap.liveness_seq = seq
        if self._on_liveness:
            self._on_liveness(obj)

    def _emit(self) -> None:
        link: LinkStats = self.link.stats if self.link else LinkStats()
        vs: CaptureStats = self.video.stats if self.video else CaptureStats()
        au: CaptureStats = self.audio.stats if self.audio else CaptureStats()
        s = self.snap
        s.t = time.perf_counter() - self.t0
        s.video_fps = vs.video_fps
        s.capture_fps = vs.capture_fps
        s.video_src = vs.source
        s.audio_dbfs = au.audio_level_dbfs
        s.audio_device = au.device
        s.audio_gated = au.audio_gated
        s.bytes_out = link.bytes_out
        s.face_sent = link.face_sent
        s.replies = link.replies
        s.rtt_ms = link.rtt_ms
        s.connected = link.connected
        s.static_s = float(getattr(vs, "static_s", 0.0) or 0.0)
        err = vs.last_error or au.last_error or link.last_error
        if err:
            s.note = err
        if self._on_snapshot:
            self._on_snapshot(s)
