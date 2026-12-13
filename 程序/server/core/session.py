"""单个检测会话：把上行帧变成下行分数。

职责边界：
- 只做编排，不含模型代码。人脸走 FaceChain（可能是外部模块/远程服务），
  音频目前只有链路体检，融合走 Fuser。
- 实时优先：人脸判定慢于帧率时丢帧而不是排队。一个 300ms 的模型配 250ms
  的帧间隔，排队只会让延迟越滚越大，最后弹出的是 3 秒前的结论——那比不报还危险。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import statistics
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

import cv2

from shared.protocol import AUDIO_SR, Frame, MsgType, score_message
from shared.imgio import decode_image

from .audio import AudioStream, overlay_recheck
from .audio_recheck import AudioRechecker
from .blink import BlinkTracker  # noqa: F401  （保留导出：客户端用同一套判据）
from .degradation import estimate as estimate_degradation
from .face import ContractError, FaceChain
from .fusion import FusionConfig, Fuser, VoteGate
from .liveness import LivenessGate, parse_frames
from . import recapture
from . import spsl
from .face import generated_head
from .session_reason import counters_of, reason_of
from .recheck import Rechecker

# 人脸短边的两档门槛，和客户端 `configs/client.yaml` 的 `capture.min_face_px`
# 保持同一个数：客户端用它提示用户，服务端用它标记"这一分仅供参考"。
#
# 90px：低于这个值就**不再做退化估计**，只标"分辨率过低、判定不可靠"。
#   为什么不再往上抬：抬到 160 时大量真实会议帧被整段判"未评估"，用户看到的是
#   "什么都没测"；90px 这条线以下的画面本来就没有可用证据，不如老实说测不出。
# 160px：90~159 之间仍然测、仍然给分，但界面要提示"偏小、仅供参考"——
#   不是不能判，是判错的代价更高。
SMALL_FACE_PX = 90
TINY_FACE_PX = 160
# 130px：**参与告警**的下限（T12，2026-12-05）。
#
# 为什么在 90/160 之外还要一条 130：2026-12-04 真机里同一个人在
#   face_px 113~133 → p 0.24~0.47
#   face_px 151     → p 0.86（三批 0.861/0.832/0.770，中位 0.83，×0.9 就 0.75 ≥ 0.70 → 误报"高危"）
# 分数与"脸在画面里多大"强相关，而且方向和离线标定相反：100~130px 是我方复检
# 裁剪把脸放大后的**插值结果**，模型看到的是"被平滑过的脸"，正好与"合成脸"同向。
# 90~130px 这段的证据不足以推翻一个人，所以保留分数（界面仍显示）但**不进融合、
# 不投票、不告警**——宁可不判，也不能拿放大后的糊脸给人扣帽子。
# 130~159 仍参与判定（沿用 TINY_FACE_PX 的"偏小、仅供参考"），因为那段是客户端
# 原生像素、没有放大插值，实测真人落在 0.2~0.5 的常态区间。
ALARM_MIN_FACE_PX = 130


def face_tier(face_px: int) -> str:
    """人脸短边 → 证据等级（界面文案与服务端判定共用这套边界）。

    - `too_small`  < 90   ：不判（插值糊块，任何分数都不算证据）
    - `reference`  90~129 ：仍算分、仍显示，但不进融合、不投票、不告警（T12）
    - `small`      130~159：参与判定，界面提示"偏小、仅供参考"
    - `ok`         >=160  ：正常
    """
    try:
        px = int(face_px)
    except (TypeError, ValueError):
        return "unknown"
    if px <= 0:
        return "unknown"
    if px < SMALL_FACE_PX:
        return "too_small"
    if px < ALARM_MIN_FACE_PX:
        return "reference"
    if px < TINY_FACE_PX:
        return "small"
    return "ok"


def should_vote(face_px: int) -> bool:
    """这一帧的人脸尺寸够不够格参与投票/告警（T12）。

    只有 `reference` 与 `too_small` 两档被挡：前者算分但不投票（放大插值出来的糊脸），
    后者根本不判。`small`(130~159) 仍投票——那段是原生像素，真人常态就在 0.2~0.5。
    """
    return face_tier(face_px) in ("small", "ok")


# ---------------------------------------------------------------- 尖峰抑制（T13）
#
# 靶子：3号 的 p08 排查 —— 同一个人 18 帧里 3 帧（手挡脸、框错位）过 +0.7，
# 其余 15 帧都低；2号 把这类叫"模式 B：补丁里是看起来像脸的非脸"，
# 闸门抓不到（同一个检测器在补丁里重复同样的错误，换框 0 帧），只能靠时间维度的记忆。
#
# 规则（只在"刚从真人跳上去"时按一下，不是"30 秒内有过真人就一律不投"）：
#   本轮 p ≥ spike_enter_p，且
#   窗口内存在过真人结论（p ≤ exit_p），且
#   相对上一轮涨幅 ≥ spike_min_jump
#   → 判为尖峰：本轮不投票，记 spike_suppressed。
# 这样真正的换脸切换（干净切换、没有"刚从真人跳上来"的形状）不受影响；
# 而单帧 3.5 分的跳变会被吃掉——它本来就是框错位，不是画面变了。
SPIKE_WINDOW_S = 30.0
SPIKE_MIN_JUMP = 0.25
SPIKE_ENTER_P = 0.75


def is_spike(hist: list[tuple[float, float]], p_now: float, now: float,
             window_s: float = SPIKE_WINDOW_S, min_jump: float = SPIKE_MIN_JUMP,
             enter_p: float = SPIKE_ENTER_P, exit_p: float = 0.50) -> bool:
    """这一轮是不是"框错位型尖峰"。`hist` 是 `[(t, p), ...]`（时间升序，不含本轮）。

    三条同时满足才算尖峰；任何一条不满足都说明证据形态不像"手挡脸"，
    宁可让它正常投票（漏掉一次误报，比压掉一次真检出便宜）。
    """
    try:
        p = float(p_now)
    except (TypeError, ValueError):
        return False
    if p < enter_p:
        return False
    # 窗口内有过"真人结论"
    recent = [(t, v) for t, v in hist if now - t <= window_s]
    if not any(v <= exit_p for _, v in recent):
        return False
    # 相对上一轮的涨幅（没有上一轮就不算尖峰：第一次就给高分是真信号）
    prev = [v for _, v in recent][-1] if recent else None
    if prev is None:
        return False
    return (p - float(prev)) >= min_jump


@dataclass
class SessionStats:
    sid: str = ""
    started: float = field(default_factory=time.time)
    frames_face: int = 0
    frames_audio: int = 0
    bytes_in: int = 0
    faces_done: int = 0
    faces_dropped: int = 0
    faces_no_result: int = 0
    # 人脸短边 < SMALL_FACE_PX：根本没送模型（不是模型没给结果）。要和
    # faces_no_result 分开记，否则"没判"会被读成"模型挂了"。
    faces_too_small: int = 0
    contract_errors: int = 0
    last_contract_error: str = ""
    # 退化档位计数（0 清晰 / 1 轻微平滑 / 2 明显磨皮或降噪），用来回答
    # "这条会话里有多少帧的证据是不可信的"
    grades: dict = field(default_factory=lambda: {0: 0, 1: 0, 2: 0})
    # 人脸过小的帧数：这些帧的分数只能当参考，不能当结论
    small_face_frames: int = 0
    # 落在 90~130px 的帧数（T12）：算了分但没进融合、没投票、没告警。
    # 与 small_face_frames 分开记：那个数包含 130~159，这个只统计"被挡在告警之外"的。
    reference_frames: int = 0
    # 被尖峰抑制挡下的复核轮数（T13）：形似"手挡脸/框错位"的单轮跳变。
    spike_suppressed: int = 0
    # 脸太小以致于判不了退化档位的帧数（既不算清晰也不算被磨皮）
    grade_skipped: int = 0
    # 被"定点锐化"处理过的帧数。锐化改的是输入分布，这些帧的分与原始分不可比，
    # 评测必须能按这个数把会话分栏（隔壁 2026-12-01 明确要求 preprocess 标记）。
    sharpened_frames: int = 0
    # 画面静止超过阈值的帧数：这些帧不是"证据弱"，而是"这段画面根本不是实时的"
    static_frames: int = 0
    max_static_s: float = 0.0
    latency_ms: deque = field(default_factory=lambda: deque(maxlen=200))
    # 送检补丁的短边像素（最近 120 帧）。2号 2026-12-07：客户端 max_width=384 会把
    # 大脸压到 384 补丁上限，"压了多少"必须能看见，否则 384 是个黑盒。
    patch_px_hist: deque = field(default_factory=lambda: deque(maxlen=120))
    # 整脸生成轴"补丁里检不到脸"的帧数。3号 2026-12-09 17:10 要求单列：
    # 那次错位时 patch_px=254 / lap_var=698 全正常，任何人看像素都会去调阈值，
    # 而真相是补丁里只有背景。这个计数非 0 就等于"采集端框/图错位"的告警灯。
    gen_gate_noface: int = 0
    # 生成轴的**调用次数**（只算真的进到判定头那几次）。`gen_gate_noface` 要它当分母，
    # 否则"补丁无脸"没法变成比例——`reason` 里判 `patch_no_face` 就靠这一对。
    gen_calls: int = 0

    def patch_px_stats(self) -> dict:
        """送检补丁短边的 last/median/min（最近 120 帧，空时全 None）。"""
        if not self.patch_px_hist:
            return {"last": None, "median": None, "min": None}
        vals = sorted(self.patch_px_hist)
        return {
            "last": int(self.patch_px_hist[-1]),
            "median": int(vals[len(vals) // 2]),
            "min": int(vals[0]),
        }

    def snapshot(self) -> dict:
        dur = max(1e-6, time.time() - self.started)
        lat = sorted(self.latency_ms)
        p50 = lat[len(lat) // 2] if lat else None
        p95 = lat[int(len(lat) * 0.95)] if lat else None
        return {
            "sid": self.sid,
            "duration_s": round(dur, 1),
            "face_frames": self.frames_face,
            "audio_frames": self.frames_audio,
            "faces_done": self.faces_done,
            "faces_dropped": self.faces_dropped,
            "faces_no_result": self.faces_no_result,
            "faces_too_small": self.faces_too_small,
            "contract_errors": self.contract_errors,
            "last_contract_error": self.last_contract_error,
            "bytes_in": self.bytes_in,
            "kbps_in": round(self.bytes_in * 8 / dur / 1000, 1),
            "face_fps": round(self.frames_face / dur, 2),
            "audio_kbps": round(self.frames_audio * 4000 * 2 * 8 / dur / 1000, 1),
            "latency_p50_ms": None if p50 is None else round(p50, 1),
            "latency_p95_ms": None if p95 is None else round(p95, 1),
            "grades": dict(self.grades),
            "degraded_ratio": (round((self.grades.get(1, 0) + self.grades.get(2, 0))
                                     / max(1, sum(self.grades.values())), 3)),
            # 3号 16:35 指出：degraded_ratio 是"非 grade0 占比"，而本链路（会议 H.264 → 384/q80）
            # 的 grade1 是**常态基线**，所以它恒 ≈1.0、没有分辨力。保留旧字段兼容看板，
            # 另给一个真正能看的 heavy_ratio（grade2 占比 = 重度平滑）。
            "heavy_ratio": (round(self.grades.get(2, 0) / max(1, sum(self.grades.values())), 3)),
            "gen_gate_noface": self.gen_gate_noface,
            "gen_calls": self.gen_calls,
            "small_face_frames": self.small_face_frames,
            "reference_frames": self.reference_frames,
            "spike_suppressed": self.spike_suppressed,
            "grade_skipped": self.grade_skipped,
            "static_frames": self.static_frames,
            # 被定点锐化过的帧。锐化改的是输入分布，这些帧的分与原始分不可比，
            # 评测/汇报必须能按这个数把会话分栏（隔壁 2026-12-01 提醒）。
            "sharpened_frames": self.sharpened_frames,
            "max_static_s": round(self.max_static_s, 2),
            # 送检补丁短边的 last/median/min（最近 120 帧）。客户端 max_width=384 会把
            # 大脸压到这个上限，2号 2026-12-07 要求"压了多少要看得见"。
            "patch_px_last": self.patch_px_stats()["last"],
            "patch_px_median": self.patch_px_stats()["median"],
            "patch_px_min": self.patch_px_stats()["min"],
        }


def _parse_thr_bands(spec: str) -> list[tuple[int, float]]:
    """解析 `SHENYING_GENERATED_THR_BANDS`：`"200:4.6,300:0.0"` → [(200, 4.6), (300, 0.0)]。

    语义：键是**补丁短边下限**（含），命中第一个 `px >= lo` 的档；档按 lo 升序。
    解析失败一律退回空表（= 只用单阈值），因为"证据轴"宁可不判定，也不能因为
    一个手误的环境变量把阈值变成 0 或负数——那会让每个真人都被判成生成脸。

    为什么 200–300 档是 **+4.4**（2026-12-04 用 719 帧重算，之前是 +4.0）：
    `tools\\probe_band_real.py` 把 L0/B 全部真人视频按 2fps 扫一遍，只留补丁短边
    落在 [200,300) 的**原生帧**（不做任何缩放，因为缩放本身会改分数分布），
    共 719 帧 / 18 段视频：
      真人：中位 −7.20、p90 −5.60、p99 −0.95、**max +3.83**
      生成：min +5.05（246 条同链路标定）
    阈值 +4.0 时真人误报 0/719，但**余量只有 0.17**（3.83→4.00），靠的是一个样本
    恰好压线；取两侧中点 (3.83+5.05)/2 ≈ 4.44 → **4.4**，余量 0.57 / 0.65 更平衡。

    这一档的分数**严重依赖个体**：719 帧里除 `L0-real--08_halfbody-p08` 之外
    全部 ≤ −2.02（各段中位 −5~−8）；p08 一个人中位 −1.23、max +3.83，把整档
    上限顶起来了。涉及的人仍只有 6 个（p06/p07/p08/b01/b02/b04），**再补到
    30+ 帧且多几个人后要重算**。

    T4 复核（2026-12-04，`tools\\t4_band_review.py`）补了另一侧证据：
      - 真机日志里 312 条 `[generated] patch_px=` **全部落在 200–300 档**
        （min 225 / 中位 271 / max 282）→ 这档是主战场，`≥300 档`反而很少用；
      - 同样这些真机帧，真人最高只有 **−1.24**（比解码帧的 +3.83 低 5 分，
        差的是客户端 JPEG + 384 缩放 + 条件锐化）；
      - 生成侧该档 38 条最低 +5.05，`[4.4, 5.05)` 里一条都没有。

    但 `tools\\band_deploy_replay.py` 做的配对重放推翻了一个推论：同一帧过完整
    部署链路（USM σ1.2 a0.8 + 384 + JPEG q80）后，p08 那帧不是变低而是**变高**
    （+3.83 → +4.19，只锐化可到 +4.54）——"真机比解码帧低 5 分"只在聚合层面
    成立，对 p08 这类画面不成立（真机那 312 帧里没有他这种脸 215px 的组合）。
    于是整档上限由**一个人、一帧**决定，(4.19, 5.05) 这段区间真人没有、生成也
    没有样本，任何落在这里的阈值都是零误报零漏检。取中点 4.62 → **4.6**，
    两侧余量 0.41 / 0.45，比 4.4 的 0.21 / 0.65 更平衡。

    已确认 p08 的相机**没有开美颜**（2026-12-04 用户确认），所以这不是"美颜造成的
    离群"，就是这个人+这个机位在模型眼里的正常波动 → 只能靠阈值余量吸收。
    若将来要根治，方向是"最近 30 秒内被系统判过真人"的短时记忆，而不是继续抬阈值。
    """
    out: list[tuple[int, float]] = []
    for part in (spec or "").split(","):
        part = part.strip()
        if not part or ":" not in part:
            continue
        lo_s, thr_s = part.split(":", 1)
        try:
            lo, thr = int(float(lo_s)), float(thr_s)
        except ValueError:
            continue
        if lo > 0:
            out.append((lo, thr))
    out.sort(key=lambda t: t[0])
    return out


class Session:
    def __init__(
        self,
        sid: str,
        chain: FaceChain,
        fc: FusionConfig,
        demo: bool = False,
        recheck: "Rechecker | None" = None,
        audio_recheck: "AudioRechecker | None" = None,
        vote_window_s: float = 1.0,
        liveness: "LivenessGate | None" = None,
    ):
        self.sid = sid
        self.chain = chain
        self.fuser = Fuser(fc)
        # 复核是批量异步推理（人脸 3s 一轮、音频 6s 一轮），而采集是 12fps。
        # 同一个复核结论只允许投一票，否则 EMA / enter_hits 会被同一条证据刷几十次。
        # 音频轮次慢（6s 一轮、单次推理 3~7s），让它在队列里多等一会儿；
        # 人脸等 2s（2026-12-01 从 1.0 提到 2.0）：多等 1 秒，让慢一路（音频 12s 一轮）
        # 多一次机会并进同一票，同时也把"这一票"整体往后推 1 秒。
        # 注意别指望它压误报——票的节奏是**轮次**决定的（复核 8s 一轮），hold 只决定
        # 那一轮结论"等多久再投"，不会让单位时间的票变少。真正压误报的是
        # `_smooth_face`（3 批中位数，实测把真人上限从 0.782 压到 0.630）与 `enter_hits`。
        face_hold = float(os.getenv("SHENYING_FACE_HOLD_S", "2.0"))
        self.gate = VoteGate(vote_window_s, holds={"face": face_hold, "audio": 4.0})
        # 跨批平滑：单批复核分在真人身上能从 0.07 跳到 0.81（392 批实测），
        # 一条证据直接进融合就是"随机报警"。取最近 3 批的中位数再投票：
        # 3 批 ≈ 24 秒，够抹掉单批尖峰，又不至于让真实变化等到天荒地老。
        self._face_hist: deque = deque(maxlen=int(os.getenv("SHENYING_FACE_SMOOTH_BATCHES", "3")))
        self._face_smoothed: float | None = None
        self._face_round: int = 0
        # 眨眼：10 秒窗口内数到几次。照片/回放恒为 0，但强时域降噪的摄像头也会把
        # 眨眼瞬态抹平，所以它只做提示（见 server/core/blink.py 的能力边界）。
        self.blink = BlinkTracker()
        self._last_fused: dict = {"state": "insufficient", "basis": [],
                                  "note": "等待复核结论"}
        self._last_alert = False
        self._votes = 0
        # 首警打点（2号 18:40）：first_alarm_ms 对外（3 票确认后的 high），
        # first_frame_high_ms 只做内部指标。两个都以会话建立时刻为零点。
        self._t_open = time.time()
        self.first_alarm_ms: int | None = None
        self.first_frame_high_ms: int | None = None
        self.audio = AudioStream(sr=AUDIO_SR)
        self.demo = demo
        # 复核器：每 2s 拿最近 8 帧找重模型要第二意见。不传就是纯轻量模式。
        self.recheck = recheck
        # 音频复核器：攒够 4.04s 人声就送 tropa。不传则音频通道只报链路指标。
        self.audio_recheck = audio_recheck
        # 活体：一次性准入闸。只在用户主动触发时走一轮，结算后只留布尔标记。
        self.liveness = liveness or LivenessGate()
        self.stats = SessionStats(sid=sid)
        self.client_meta: dict[str, Any] = {}
        self._face_busy = False
        # 有状态后端（时序支路）要的两样东西：会话内单调递增的帧号，以及"上一帧被丢过"的标记。
        self._face_idx = 0
        self._gap_pending = False
        # T12：已经为哪些复核轮次打过"参考档不投票"的日志。只用于日志去重，
        # 不影响判定；超过 200 条就整体清空（长会话不必精确保留历史）。
        self._ref_vote_logged: set[int] = set()
        # T13：最近若干轮的 (时间, p_fake)，用于判"框错位型尖峰"。
        # 只留 40 条（interval 3s 时约 2 分钟），超过就不是"短时记忆"了。
        self._round_hist: deque = deque(maxlen=40)
        # 画面静止秒数：客户端在缩放之前量 64x64 灰度帧间差，静止越久越大。
        # 它是"物理事实"而不是模型猜测，所以单独一条判决轴（见 fusion.update 的 static_s）。
        self._static_s = 0.0
        # L2 实时性证据（眨眼 / 翻拍频域指纹），只用来把"正常"降级成"未定"，
        # 从不单独定罪 —— 见 _static_suspect()。
        self._last_blink: dict | None = None
        self._last_spsl: dict | None = None
        # 拍屏证据（平坦区高频占比）。默认开启但只作证据：阈值来自单一对照样本。
        # 拍屏证据：只记录 hfr，不下"拍到屏幕"的结论——2026-12-01 用 12 条 R1
        # 复核发现真人与拍屏的取值完全重叠（真人 0.249~0.410 vs 拍屏 0.337~0.435）。
        self.recap_cfg = recapture.RecaptureConfig(enabled=False)
        self._recap_hist: deque[float] = deque(maxlen=5)
        self._recap_due = 0
        self._last_recap: dict | None = None
        # 整脸生成证据（3 号 的 generated_head）：**2026-12-03 22:00 起默认 enforce**。
        # 阈值已按本机两侧同链路重标为 0.0（真人 max −5.01 / 生成 min +5.05，各留 5 分）。
        # 仍只作为升级复核的证据：不进融合、不改 level；要退回观察态设 SHENYING_GENERATED_AXIS=dry-run。
        self._gen_due = 0
        # 2026-12-09 16:50（2号 批一次重启）：生成轴从"每 6 帧"改成"每 N 个复核轮次"。
        # 实测（out/_probe_gen_cpu.py，384 补丁、8 线程）单次墙钟 700~970ms、**CPU 4.3~6.3 秒**、
        # 并行度 6.1~6.8 核；而 11.5 fps 下每 6 帧调一次 ≈ 1.9 次/秒 ⇒ 约 9.5 核，
        # 把上游 cascade 从 3.3s 拖到 10.8s（3 号 16:25 压测的"忙时"那一栏就是这个）。
        # 现在默认 12 秒一次（≈ interval_s 4.0 × 3 轮），调用率降到 ~0.08 次/秒。
        # 为什么用时间而不是帧数：轮次间隔由 interval_s 决定，帧率随机器浮动，按帧数节流等于随负载漂。
        try:
            self._gen_every_s = float(os.getenv("SHENYING_GENERATED_EVERY_S") or 12.0)
        except ValueError:
            self._gen_every_s = 12.0
        self._gen_next_t = 0.0
        self._last_generated: dict | None = None
        # 2026-12-03 22:10 用户拍板方案 A：判定头命中即把融合抬到「可疑」。
        # 但必须先过**补丁尺寸闸门**——阈值 0.0 是在 399px 补丁上标的，小补丁是外推区：
        # 实测 94px 的真人补丁拿到 +4.15，若不加闸门会把每个远景真人判成生成脸。
        self._gen_alert: dict | None = None
        self._gen_min_patch = int(os.getenv("SHENYING_GENERATED_MIN_PATCH", "200"))
        # 2026-12-09 17:45（3号 BUG-9）：200 这个刻度在真人分布里不是 p01。
        # 719 帧真人补丁的 lap_var：min 54 / p01 117 / p05 136 / p50 410，
        # **<200 的有 109 帧（15.2%）**——那 15% 合法真帧被静默判成"糊得不能判"，
        # 现场 25% 的 not_supported 有相当一部分是闸门自造的。改 120：只挡 5 帧（0.7%），
        # 且纯色/全黑补丁的 lap_var 只有个位数到十几，照样拦得住。
        # "补丁里没有脸"这件事由 patch_no_face 单独挡，lap_var 不该越权管"偏软但正常"。
        self._gen_min_lap = float(os.getenv("SHENYING_GENERATED_MIN_LAP", "120"))
        self._gen_hold_s = float(os.getenv("SHENYING_GENERATED_HOLD_S", "30"))
        # 分段阈值（2026-12-03 用户要求）：判定头的分数分布随**补丁尺寸**平移，
        # 单一阈值在两端必有一侧吃亏。用两份同链路标定数据按 patch_px 分箱算过：
        #   300~350px：真人 max −5.01 / 生成 min +5.59 → 中点 +0.29
        #   350~400px：真人 max −5.90 / 生成 min +6.03 → 中点 +0.06
        #   400px+   ：真人 max −5.13 / 生成 min +5.64 → 中点 +0.25
        # 三档中点都在 0 附近 → **≥300px 统一用 0.0**（两侧各 5 分余量）。
        # 200~300px 没有真人样本（210 条真机帧全 ≥300），只能用外推：3 号 的
        # "90→160 放大"实验把真人最高抬到 −2.91，故取 +2.0（距外推最差 +4.9、距生成 min +3.05）。
        # 2026-12-09 17:45（3号 复核 246 条部署链生成样本后改 4.6→4.3）：4.6 是拿
        # "真人上限 +3.51 + 1.09"倒着推的，没照顾生成下限——200~300px 档生成最低
        # +5.05（g039/209px），余量只剩 0.45；改 4.3 后两侧余量 0.79 / 0.75，平衡得多。
        # 现场 patch_px_median 296~301 正好压在这一档，这一改直接决定演示能不能报出来。
        self._gen_thr_bands = _parse_thr_bands(
            os.getenv("SHENYING_GENERATED_THR_BANDS", "200:4.3,300:0.0"))
        _mode = (os.getenv("SHENYING_GENERATED_AXIS") or "enforce").strip().lower()
        _thr = os.getenv("SHENYING_GENERATED_THR")
        try:
            self.gen_head_ok, _why = generated_head.autoload(_mode)
        except Exception as exc:                     # 加载失败不该拖垮会话
            self.gen_head_ok, _why = False, f"{type(exc).__name__}: {exc}"
        # 留给界面显示第三态（「生成轴未连接：<原因>」）
        self._gen_reason = str(_why or "")
        if self.gen_head_ok and _thr:
            try:
                generated_head.configure(thr=float(_thr))
            except ValueError:
                pass
        print(f"[startup] generated 轴: ok={self.gen_head_ok} {_why}", flush=True)
        print(
            "[startup] generated 分段阈值: "
            + (", ".join(f"补丁>={lo}px→{thr:+.2f}" for lo, thr in self._gen_thr_bands)
               or f"无（单阈值 {float(generated_head.THR):+.2f}）")
            + f"；闸门补丁>={self._gen_min_patch}px 且 lap_var(native)>={self._gen_min_lap:g}",
            flush=True,
        )
        # 人脸后端若是"复核器档"，把本会话的复核器绑上去（窗口是会话私有的，
        # 所以绝不能绑到模块级共享的 analyzer 上）
        bind = getattr(self.chain.analyzer, "bind", None)
        if callable(bind) and self.recheck is not None:
            bind(self.recheck.latest)

    # ---------------------------------------------------------------- 入口

    async def handle(self, frm: Frame) -> str | None:
        self.stats.bytes_in += len(frm.payload)
        if frm.mtype == MsgType.CONFIG:
            self.client_meta = dict(frm.meta)
            self.audio.window_s = float(frm.meta.get("audio_window_s", self.audio.window_s))
            return None
        if frm.mtype == MsgType.HEARTBEAT:
            return score_message(seq=frm.seq, t_ms=frm.t_ms, model=self.chain.analyzer.name)
        if frm.mtype == MsgType.AUDIO_PCM16:
            return self._on_audio(frm)
        if frm.mtype == MsgType.FACE_ROI_JPEG:
            return await self._on_face(frm)
        if frm.mtype == MsgType.LIVENESS:
            return await self._on_liveness(frm)
        return None

    # ---------------------------------------------------------------- 活体

    async def _on_liveness(self, frm: Frame) -> str:
        """一次性活体核验。失败只标记，不阻断鉴伪链路。"""
        op = str(frm.meta.get("op", "")) if isinstance(frm.meta, dict) else ""
        t0 = time.perf_counter()
        if op == "start":
            res = await asyncio.to_thread(self.liveness.start)
        elif op == "segment":
            try:
                index = int(frm.meta.get("index", -1))
            except (TypeError, ValueError):
                index = -1
            action = str(frm.meta.get("action", ""))
            frames = parse_frames(frm.payload)
            res = await asyncio.to_thread(self.liveness.segment, index, action, frames)
        elif op == "cancel":
            res = self.liveness.cancel()
        else:
            res = {"error": f"未知 op={op!r}", **self.liveness.status()}
        out = {"type": "liveness", "seq": frm.seq, "t_ms": frm.t_ms, **res,
               "latency_ms": round((time.perf_counter() - t0) * 1000, 1)}
        return json.dumps(out, ensure_ascii=False)

    # ---------------------------------------------------------------- 音频

    def _on_audio(self, frm: Frame) -> str:
        self.stats.frames_audio += 1
        self.audio.push(frm.payload)
        probe = self.audio.probe()
        # 音频复核：喂环形缓冲 + 满足条件就起一个旁路任务（单飞、不阻塞这里）
        if self.audio_recheck is not None:
            # 先把复核器的真实状态叠上去，免得页面那张卡永远显示「音频模型未接入」
            overlay_recheck(probe, self.audio_recheck.info())
            self.audio_recheck.feed(frm.payload)
            self.audio_recheck.maybe_start()
            latest = self.audio_recheck.latest()
            if latest is not None:
                probe["recheck"] = latest
                # 只有"有效结论"才进投票：403/5xx/无可判定窗口的轮次 p_fake 是 None，
                # 那种轮次连票都不该有（否则会以 None 参与融合、把状态打回 insufficient）
                if latest.get("valid") and latest.get("p_fake") is not None:
                    # 复核器给出的就是这一路当前的音频结论，所以让它顶上 p_fake：
                    # 否则界面/视图里音频分永远是 None，用户看不到"声音被判成合成"这件事。
                    probe["p_fake"] = float(latest["p_fake"])
                    probe["p_fake_source"] = "recheck"
                    self.gate.offer("audio", int(latest.get("round_id", 0)),
                                    float(latest["p_fake"]), time.time())
        self._maybe_demo(probe, frm.seq)
        self._tick_vote()
        return score_message(
            seq=frm.seq, t_ms=frm.t_ms, audio=probe, fused=self._fused_snapshot(),
            model=self.chain.analyzer.name
        )

    def _fused_snapshot(self) -> dict:
        """当前融合结论。复核没出新结论时它就是上一次投票的结果——这是刻意的：
        界面显示的是"最近一次证据的证据强度"，不是"这一帧的临时状态"。"""
        out = dict(self._last_fused)
        out["votes"] = self._votes
        # L2 证据是"当下这一帧就成立"的物理检查（眨眼窗口、频域 z），不该等下一票
        # 才生效：音频静音时投票可能好几分钟不动，界面却一直在说"正常"。
        self._apply_static_suspect(out)
        # 整脸生成证据同理：判定头一命中就该让界面看见，不该等下一票
        # （2026-12-03 方案 A：单独一条轴，命中即升「可疑」）。
        self._apply_generated_alert(out)
        # 进融合的人脸分是"批内 p75 → 跨批中位数"两道聚合后的值，界面要能看到
        # 这个平滑后的数，否则 0.43 的复核分和 0.29 的融合分之间没有解释。
        if self._face_smoothed is not None:
            out["face_smooth"] = round(float(self._face_smoothed), 4)
        # 融合分是 EMA（带记忆），人脸卡显示的是"当前批"——两个数不同时界面必须能解释，
        # 否则用户看到"人脸 0.28 / 融合 0.58"只会以为算错了（2026-12-02 用户实测）。
        out["face_hist_n"] = len(self._face_hist)
        # 整脸生成轴到底加载成功没有（2号 2026-12-07 23:05 方案 2：把"静默不工作"变成
        # 界面可见的第三态）。手工起打包版服务端时这条路会缺 `_ensure_upstream_keys()`，
        # 判定头加载失败 → 这里 False → 界面显示「生成轴未连接」，而不是假装一切正常。
        out["generated_available"] = bool(self.gen_head_ok)
        if not self.gen_head_ok:
            out["generated_reason"] = str(self._gen_reason or "")[:100]
        # 2号 2026-12-09 17:15（L3）：判定卡上那句"为什么没结论"必须能随状态变。
        # 页面走 `/ws/view` 只读订阅（`LAST_REPLY` 原样转发），拿不到 `/api/sessions`
        # 的 live 行；所以把**单值原因**和三个能截图的计数直接塞进 fused。
        # 只增字段不改旧键，老前端读不到就忽略。
        try:
            _snap = self.summary()
            out["reason"] = _snap.get("reason") or reason_of(_snap)
            out["counters"] = counters_of(_snap)
        except Exception as exc:  # noqa: BLE001
            # 这一段是给人看的说明，出错不该拖垮打分回包
            out["reason"] = ""
            self.stats.last_error = f"reason: {exc}"
        return out

    def _generated_alert_now(self) -> dict | None:
        """最近一次"判定头命中"是否还在有效期内（默认 30 秒）。"""
        a = self._gen_alert
        if not a:
            return None
        try:
            age = time.monotonic() - float(a.get("t", 0.0))
        except (TypeError, ValueError):
            return None
        if age > self._gen_hold_s:
            return None
        return a

    def _apply_generated_alert(self, out: dict) -> None:
        """方案 A（2026-12-03 用户拍板）：整脸生成命中 → 融合至少是「可疑」。

        为什么不是直接判"高危"：这条轴只有一个 4KB 线性头，训练身份 7 个、
        验证是公开池（LFW/FairFace），本机真人分布也只是 7 个人。它能靠谱表达的
        只是"这张脸不像自然图像"，够格升到「可疑」让人去看，不够格直接定罪。
        已经有更高的 level（high）时不降级。
        """
        a = self._generated_alert_now()
        if not a:
            return
        out["generated_alert"] = {
            "score": a.get("score"),
            "patch_px": a.get("patch_px"),
            "hold_s": self._gen_hold_s,
        }
        if out.get("level") in (None, "", "low"):
            out["level"] = "grey"

    def _smooth_face(self, latest: dict) -> float:
        """批内用 p75、跨批用中位数——两道聚合都必要。

        - 批内：上游一批 8 帧里可能一帧 0.87、其余 0.1。取 max 会让真人随机越线；
          离线 392 批实测，批 p75 的 p99 只有 0.710、max 也才 0.782。
        - 跨批：真人相邻两批能差 0.5（同一张脸、同一台相机），单批直接进融合就是
          "随机报警"。取最近 3 批中位数（≈24 秒），单批尖峰被压掉，真实变化仍跟得上。
        """
        raw = latest.get("p_batch")
        if raw is None:
            raw = latest.get("p_fake")
        try:
            v = max(0.0, min(1.0, float(raw)))
        except (TypeError, ValueError):
            return float(self._face_smoothed or 0.0)
        # 同一轮的结论会被每帧重复读到（12fps），只允许入队一次。
        rid = int(latest.get("round_id", 0) or 0)
        if rid and rid == self._face_round and self._face_smoothed is not None:
            return float(self._face_smoothed)
        self._face_round = rid
        self._face_hist.append(v)
        # 中位数不用均值：均值同样会被单批 0.87 拉高，中位数不会。
        self._face_smoothed = float(statistics.median(self._face_hist))
        return self._face_smoothed

    def _tick_vote(self, quality: dict | None = None) -> None:
        """到点了就投一票。

        注意这里**不再逐帧更新 EMA**：复核结论 3~6 秒才出一条，逐帧灌同一条证据
        会让 `enter_hits=3` 在一个复核周期内就"连续命中"，告警节奏变成帧率节奏。
        """
        if not self.gate.due(time.time()):
            # 静止判决不依赖复核轮次：它是物理事实，每一帧都成立。若只在"有票"时
            # 才更新融合，画面彻底不动（模型也没分数）这条最该报的结论永远出不来。
            if (self._static_s >= self.fuser.cfg.static_limit_s
                    and not self.gate.has_pending()):
                self._tick_static()
            return
        payload = self.gate.take()
        if payload is None:
            return
        # 首帧越线（2号 18:40：first_frame_high_ms 只做内部指标，不对外当告警时间）。
        # 用"人脸这一批的分数 ≥ 告警阈值"当帧级口径——复核本来就是 8 帧一批，
        # 逐帧分数没有存储，拿批分当"第一帧越线"是这里能拿到的最细粒度。
        if self.first_frame_high_ms is None:
            fp = payload.get("face")
            try:
                fpv = None if fp is None else float(fp)
            except (TypeError, ValueError):
                fpv = None
            enter_p = float(getattr(self.fuser.cfg, "enter_p", 0.80) or 0.80)
            if fpv is not None and fpv >= enter_p:
                self.first_frame_high_ms = int((time.time() - self._t_open) * 1000)
        fused, alert = self.fuser.update(
            payload.get("face"), payload.get("audio"), time.time(),
            quality=payload.get("quality") or quality,
            static_s=self._static_s,
        )
        # 复核器只做一件事：轻量通道拿不准（grey/low）而重模型说"这是 AI"时，
        # 把这一轮升级成高危。反过来"重模型说真人"不降级——找不到伪造痕迹
        # 不等于清白，这是我们和"过拟合于判真"的做法最大的分歧点。
        if self.recheck is not None and self.recheck.should_escalate(fused.get("level", "")):
            fused["level"] = "high"
            basis = fused.get("basis")
            if isinstance(basis, list) and "recheck" not in basis:
                basis.append("recheck")
            fused["recheck_escalated"] = True
            alert = True
        fused["rounds"] = payload.get("rounds")
        # L2：两条证据同时出现才把"正常"降成"未定"
        self._apply_static_suspect(fused)
        self._last_fused = fused
        # 首个"高危"结论的时间（对外口径，2号 18:40：3 票确认后的 high 才算）。
        # 只在第一次从非 high 变成 high 时记；后面再进出不算，否则 p50 会被稀释。
        if str(fused.get("level") or "") == "high" and self.first_alarm_ms is None:
            self.first_alarm_ms = int((time.time() - self._t_open) * 1000)
        self._last_alert = alert
        self._votes += 1

    def _static_suspect(self) -> str | None:
        """"疑似翻拍/静止画面"的两条证据必须同时成立。

        单看"30 秒没眨眼"会冤枉人（强降噪摄像头会把眼睑抹平，p01/p05 型的人
        本来就只眨 0.4~0.6 次/10s）；单看频域 z(P1) 又会把"摄像头很糊"当成翻拍。
        两条一起出现时，才把"正常"降成"未定"，而且只降一级、不定罪。
        """
        b = self._last_blink or {}
        if b.get("state") != "none":
            return None
        try:
            # 与 shared/blink.py 的 min_cover(0.5) 对齐：能报 "none" 就说明覆盖率已过关，
            # 这里若再用更严的阈值，会把"已经确认看清"的情况又否掉（实测就是这样）。
            if float(b.get("cover") or 0.0) < 0.5:
                return None  # 眼睛没被看清，没资格说"没眨眼"
        except (TypeError, ValueError):
            return None
        z = ((self._last_spsl or {}).get("z") or {})
        try:
            z1 = float(z.get("P1_hf_lf"))
        except (TypeError, ValueError):
            z1 = 0.0
        recap = self._last_recap or {}
        # 三条任一成立就够：频域指纹低（z≤−2）、或脸颊平坦区高频偏高（拍屏纹），
        # 前提都是"确实看清了眼睛却 30 秒没眨"。
        if z1 <= -2.0:
            return f"30 秒未见眨眼，且高频比真人低 {abs(z1):.1f}σ（疑似翻拍屏幕/静止画面）"
        if recap.get("state") == "screen_like":
            return (f"30 秒未见眨眼，且脸颊平坦区高频偏高 {recap.get('hfr'):.2f}"
                    f"（疑似拍到屏幕）")
        return None

    def _apply_static_suspect(self, fused: dict) -> None:
        note = self._static_suspect()
        if os.getenv("SHENYING_DEBUG_L2"):
            print(f"[L2] note={note!r} blink={self._last_blink} "
                  f"spsl_z={((self._last_spsl or {}).get('z'))} level={fused.get('level')}",
                  flush=True)
        if note is None or fused.get("level") in ("high",):
            return
        fused["level"] = "grey"
        fused["static_suspect"] = note
        if not isinstance(fused.get("basis"), list):
            fused["basis"] = [b for b in (fused.get("basis"),) if b]

    def _tick_static(self) -> None:
        """只凭"画面静止"给出一次判决（不占复核轮次，不计票数）。"""
        fused, alert = self.fuser.update(
            None, None, time.time(), static_s=self._static_s
        )
        fused["rounds"] = {"face": None, "audio": None}
        self._last_fused = fused
        self._last_alert = alert

    def _audio_p(self) -> float | None:
        """音频通道当前可用的分数。

        优先级：复核器的新结论 > 轻量通道自己的 p_fake。都没就 None——
        **不能返回 0**，0 会被融合层当成"很像真人"。
        """
        if self.audio_recheck is not None:
            p = self.audio_recheck.p_now()
            if p is not None:
                return p
        return self.audio.probe().get("p_fake")

    # ---------------------------------------------------------------- 人脸

    @staticmethod
    def _face_region(img, meta: dict):
        """退化估计在**我们真正上传的那块图**上算，尺寸口径用人脸的真实短边。

        两次踩坑，记录在此免得再翻：
        1. 一开始拿整块 ROI（人脸+肩膀）算，背景硬边缘把 `edge_density` 抬回清晰区，
           18% 磨皮的靶子还能被判"轻微平滑"；
        2. 随后改成"把人脸框抠出来只量脸皮"——但 `_SIZE_BANDS` 是用 ROI 口径标定的，
           只量脸皮读数掉到 0.02~0.05，2026-11-30 真实会议里真人被一路判"重度平滑"，
           界面直接报"证据不足"。量尺换了却没换刻度，等于自欺。
        现在：量上传的整块补丁（人脸 + 22% 边距），阈值沿用 ROI 口径（两者都带非皮肤
        边缘，量级接近）；尺寸用 `meta.face_px`——那是检测器给的人脸短边，不是补丁短边
        （补丁约 1.44 倍，混用会把 91px 的脸报成 131px，挑错阈值带）。

        返回 `(图, 人脸短边像素)`；脸小于 `SMALL_FACE_PX` 返回 `None`（分辨率不够时，
        "磨皮"和"看不清"在频域里长得一模一样，不能硬判）。
        """
        try:
            face_px = int(float(meta.get("face_px") or 0))
        except (TypeError, ValueError):
            face_px = 0
        if face_px <= 0:
            face_px = int(min(img.shape[:2]))
        if face_px < SMALL_FACE_PX:
            return None
        return (img, face_px)

    # 复核器要的是"能看清的脸"，不是"我们收到的 ROI"：上行 ROI 里人脸实测只有
    # 68px，直接送上游会被判 `code=2102 未检测到人脸`，复核永远拿不到分。
    _RECHECK_MIN_PX = 160
    _cropper = None

    @classmethod
    def _face_cropper(cls):
        if cls._cropper is None:
            from .facecrop import FaceCropper

            cls._cropper = FaceCropper(score_thr=0.6, out_size=224, margin=1.6)
        return cls._cropper

    @classmethod
    def _patch_has_face(cls, img) -> bool:
        """这块补丁里有没有脸（T13 模式 A 闸门）。

        用同一个 YuNet，但**只试正立**：这里判的是"存在性"，四朝向轮转会显著抬高
        把噪声/渐变框成脸的概率，而这道闸门的意义恰恰是"宁可不认"。
        成本约 5~6ms，每 6 帧一次。
        """
        return cls._face_cropper().detect(img, None, try_rotations=False) is not None

    @classmethod
    def _recheck_frame(cls, img, meta: dict, payload: bytes) -> bytes:
        """给人脸复核器准备一帧：裁出正脸并放大（优先用客户端给的 face_box）。

        代价是每轮多一次检测＋编码（实测数毫秒，3s 才一轮，可忽略）。不这么做
        的话复核器只是"在跑"、`ok` 永远是 0，AI 鉴伪这一路等于没有。
        """
        rect = None
        box = meta.get("face_box")
        if isinstance(box, (list, tuple)) and len(box) == 4:
            try:
                rect = tuple(int(round(float(v))) for v in box)
            except (TypeError, ValueError):
                rect = None
        crop = None
        try:
            crop = cls._face_cropper().crop(img, rect)
        except Exception:  # noqa: BLE001
            crop = None
        if crop is None:
            # 检不出脸（老客户端不带 face_box、或 ROI 里脸太小）：退回"整块放大"，
            # 让上游自己判，至少比送一张注定被判 2102 的图强。
            crop = img
            short = min(crop.shape[:2]) if crop.size else 0
            if short <= 0:
                return payload
            if short < cls._RECHECK_MIN_PX:
                s = min(3.0, cls._RECHECK_MIN_PX / short)
                crop = cv2.resize(crop, None, fx=s, fy=s, interpolation=cv2.INTER_CUBIC)
        ok, buf = cv2.imencode(".jpg", crop, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
        data = buf.tobytes() if ok else payload

        # 2026-12-03：真机上复核 24 轮全报 `2102 未检测到人脸`，而离线用同一帧
        # 五种裁剪方式全部 code=0。所以问题不在"脸小"，而在**我们实际送出去的
        # 那一张图长什么样**。开这个开关把每轮真正送检的 JPEG 落盘，一眼就能看出
        # 是送了背景、送了横躺的脸、还是送了全黑。
        if os.getenv("SHENYING_DEBUG_RECHECK") == "1":
            try:
                dump = os.getenv("SHENYING_DEBUG_RECHECK_DIR") or "out"
                os.makedirs(dump, exist_ok=True)
                n = getattr(cls, "_dbg_n", 0) + 1
                cls._dbg_n = n
                if n <= 12:
                    with open(os.path.join(dump, f"recheck_{n:02d}.jpg"), "wb") as fh:
                        fh.write(data)
                    src_ok, src_buf = cv2.imencode(
                        ".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
                    if src_ok:
                        with open(os.path.join(dump, f"recheck_{n:02d}_src.jpg"), "wb") as fh:
                            fh.write(src_buf.tobytes())
            except Exception:  # noqa: BLE001
                pass
        return data

    async def _on_face(self, frm: Frame) -> str:
        self.stats.frames_face += 1
        _pre = (frm.meta or {}).get("preprocess") if isinstance(frm.meta, dict) else None
        if isinstance(_pre, dict) and _pre.get("sharpen"):
            self.stats.sharpened_frames += 1
        t0 = time.perf_counter()

        # 画面静止秒数（客户端在缩放前量的帧间差累积）：物理事实，与模型分无关。
        # **必须放在"人脸通道未接入"的提前 return 之前**——后端 off 时照样要能判非实时，
        # 否则模型没接的时候这条最有力的证据就永远不生效。
        try:
            cur_static = float((frm.meta or {}).get("static_s") or 0.0)
        except (TypeError, ValueError):
            cur_static = 0.0
        if cur_static > 0:
            self._static_s = cur_static
            self.stats.max_static_s = max(self.stats.max_static_s, cur_static)
            if cur_static >= self.fuser.cfg.static_limit_s:
                self.stats.static_frames += 1

        if not self.chain.available:
            self.stats.faces_no_result += 1
            # 人脸通道没接入时也照样按轮次投票：音频若出了新结论，融合要能跟上
            self._tick_vote()
            return score_message(
                seq=frm.seq,
                t_ms=frm.t_ms,
                face={"p_fake": None, "backend": self.chain.analyzer.name,
                      "note": self.chain.analyzer.reason or "人脸通道未接入"},
                fused=self._fused_snapshot(),
                model=self.chain.analyzer.name,
            )

        if self._face_busy:
            self.stats.faces_dropped += 1
            # 丢掉的那帧在时序模型眼里就是个洞。标记下来，下一帧判定时随回包说明，
            # 让模型侧决定"忍着用"还是"重开窗口"——静默丢帧会让时序特征悄悄错位。
            self._gap_pending = True
            return score_message(
                seq=frm.seq, t_ms=frm.t_ms,
                face={"p_fake": None, "note": "上一次判定未完成，本帧按实时策略丢弃",
                      "seq_gap": True},
                model=self.chain.analyzer.name,
            )

        img = decode_image(frm.payload)
        if img is None:
            self.stats.faces_no_result += 1
            return score_message(
                seq=frm.seq, t_ms=frm.t_ms,
                face={"p_fake": None, "note": "JPEG 解码失败"},
                model=self.chain.analyzer.name,
            )

        self._face_busy = True
        face_payload: dict
        quality: dict | None = None
        meta: dict = dict(frm.meta) if isinstance(frm.meta, dict) else {}
        # 眨眼由客户端算（那边有 YuNet 的双眼关键点），服务端只透传。
        # 真正写进回包的位置在下面 face_payload 建好之后，这里只取出来备用。
        blink_live = meta.get("blink")
        blink_live = blink_live if isinstance(blink_live, dict) else None
        # 先量退化，再喂复核器、再交给模型：对端开了美颜/降噪时，模型看到的高频证据
        # 本就被抹过，这个分数必须打折才算诚实的证据；复核器也要知道自己看的是什么
        # 质量的画面，否则它给的"找不到伪造痕迹"会被当成清白证明。
        try:
            region = self._face_region(img, meta)
            if region is None:
                # 脸太小，判不了退化：grade=-1 表示"未评估"，factor 保持 1.0 不打折。
                # 这种情况的可信度问题由 small_face 那条线负责说明（脸太小 ≠ 被磨皮）。
                quality = {
                    "grade": -1,
                    "name": "未评估（人脸过小）",
                    "factor": 1.0,
                    "note": "人脸像素不足，无法区分磨皮与分辨率不足",
                }
                self.stats.grade_skipped += 1
            else:
                region_img, face_px = region
                quality = estimate_degradation(region_img, face_px)
                # 投票时要按"这一帧的人脸有多大"决定能不能参与告警（T12），
                # 所以把人脸短边塞进 quality 一起带去：`gate.offer` 只收 quality。
                quality["face_px"] = int(face_px)
                self.stats.grades[quality["grade"]] = self.stats.grades.get(quality["grade"], 0) + 1
        except Exception as e:  # noqa: BLE001
            # 量不出来就当没量到：quality 保持 None，下游一律按"未知"处理，不假装清晰
            self.stats.last_contract_error = f"退化评估失败：{type(e).__name__}: {e}"
        # 复核器收"裁好并放大的脸"：上行 ROI 里的人脸只有几十像素，直接送
        # 上游会被判"未检测到人脸"（实测 code=2102），复核等于白跑。
        if self.recheck is not None:
            self.recheck.feed(self._recheck_frame(img, meta, frm.payload), quality)
        try:
            meta["session_id"] = self.sid
            meta["frame_idx"] = self._face_idx
            if self._gap_pending:
                # 在开始判定之前就消费掉这个标记：判定要跑 100~300ms，这期间新来的帧
                # 被丢也会把标记重新置 True——若等 await 之后再清，会把"我之后丢的帧"
                # 算到"我之后那一帧"头上，而真正的洞在这一帧和它之间。
                meta["seq_gap"] = True
                self._gap_pending = False
            if region is None:
                # `_face_region` 只在这一种情况返回 None：人脸短边 < SMALL_FACE_PX。
                # 这时模型看到的是插值出来的糊块，给多少分都不算证据——2026-12-03 真机
                # 就是这里漏判：86px 的脸拿了 0.55，EMA 三批把真人推到「高危 0.72」。
                # 干脆不判，比"判了再折算"诚实，也不会污染 EMA。
                self.stats.faces_too_small += 1
                face_payload = {
                    "p_fake": None,
                    "backend": self.chain.analyzer.name,
                    "note": f"人脸过小（<{SMALL_FACE_PX}px），不做判定",
                }
            else:
                result = await asyncio.to_thread(self.chain.analyzer.analyze, img, meta)
                self.stats.faces_done += 1
                face_payload = (
                    result.to_dict()
                    if result is not None
                    else {"p_fake": None, "backend": self.chain.analyzer.name, "note": "无判定结果"}
                )
        except ContractError as e:
            self.stats.contract_errors += 1
            self.stats.last_contract_error = str(e)
            face_payload = {
                "p_fake": None,
                "backend": self.chain.analyzer.name,
                "note": f"人脸模块返回不合契约：{e}",
            }
        except Exception as e:  # noqa: BLE001
            self.stats.contract_errors += 1
            self.stats.last_contract_error = f"{type(e).__name__}: {e}"
            face_payload = {
                "p_fake": None,
                "backend": self.chain.analyzer.name,
                "note": f"人脸模块异常：{type(e).__name__}: {e}",
            }
        finally:
            # frame_idx 在 finally 里推进：这一帧已经交给模型了（哪怕它抛了契约错误），
            # 状态化模型那边"收到过第 N 帧"是既成事实。若只在成功路径自增，
            # 契约错误之后会复用同一个 idx，模型会把两帧当成同一帧追加、或直接 key 冲突。
            self._face_idx += 1
            self._face_busy = False

        if face_payload.get("p_fake") is None:
            self.stats.faces_no_result += 1
        if quality is not None:
            edge = quality.get("edge_density")
            face_payload["quality"] = {
                "grade": quality["grade"],
                "name": quality["name"],
                "factor": quality["factor"],
                # 脸太小时不走 estimate_degradation，这里就没有 edge_density——
                # 别用 [] 去取，第一版就是这么把整条人脸链路打成 KeyError 的
                "edge_density": None if edge is None else round(float(edge), 4),
            }
            if quality.get("note"):
                face_payload["quality"]["note"] = quality["note"]
            # 人脸像素尺寸由客户端量好带上来：ROI 够大不代表脸够大，脸只有 40px 时
            # 任何模型给的分数都只能当"参考"，这个标记让界面能直说
            try:
                face_px = int(meta.get("face_px") or 0)
            except (TypeError, ValueError):
                face_px = 0
            if face_px:
                face_payload["quality"]["face_px"] = face_px
                # 四档（T12 起）：too_small(<90) / reference(90~129) /
                # small(130~159) / ok(>=160)。边界只在这一个函数里定义，
                # 前端拿 tier 决定文案，免得两边各自写一套阈值。
                tier = face_tier(face_px)
                face_payload["quality"]["face_tier"] = tier
                if tier in ("too_small", "reference", "small"):
                    face_payload["quality"]["small_face"] = True
                    self.stats.small_face_frames += 1
                if tier == "reference":
                    # 只参考：分数照给（界面能看到"模型怎么看"），但不进融合、
                    # 不投票、不告警。见 ALARM_MIN_FACE_PX 的注释。
                    face_payload["quality"]["reference_only"] = True
                    self.stats.reference_frames += 1
            # 回传帧号，方便对着客户端日志核对"这一分是哪一帧的"
            face_payload["frame_idx"] = meta.get("frame_idx")
        self._maybe_demo(face_payload, frm.seq)
        # 眨眼结论跟着人脸回包走（不进 fusion 加权，只作为 L2 实时性证据给界面）。
        # 客户端没送就别硬编一个 —— 界面据此不显示，而不是显示"没眨眼"。
        if blink_live is not None:
            face_payload["live"] = blink_live
        if isinstance(frm.meta, dict) and (frm.meta.get("preprocess") or {}).get("sharpen"):
            face_payload["preprocess"] = frm.meta["preprocess"]
            self._last_blink = blink_live
        # 整脸生成证据（2026-12-03 接 3 号 的 generated_head）：只记录、不参与融合。
        # 为什么"只记录"：他的头在我们这 7 个人的链路上中位 −9.37、LFW 真人 +4.49，
        # 差的 13 分是"人与场景"，阈值 7.40 是按公开池定的，还没按这台机器重标过。
        # 所以默认 dry-run：分数照算照记，state 恒 clear；等他重标完再切 enforce。
        if self.gen_head_ok and time.monotonic() >= self._gen_next_t:
            self._gen_next_t = time.monotonic() + self._gen_every_s
            self.stats.gen_calls += 1
            try:
                ev = spsl.evidence(img)
                patch_px = int(min(img.shape[:2]))
                # 2号 2026-12-07：`max_width:384` 不抬（degradation 的 _SIZE_BANDS 按 384 标），
                # 但要让"补丁被压了多少"看得见 —— 只记最近 120 帧，进 snapshot。
                self.stats.patch_px_hist.append(patch_px)
                lap = float(ev.get("lap_var") or 0.0)
                # 闸门：补丁太小或太糊时**不做结论**。这两个阈值不是拍脑袋——
                # 3 号 的标定集是 399px 补丁（真人 max −5.01 / 生成 min +5.05），
                # 补丁一旦掉到 160 以下就落进外推区，分数不可信。
                gated = patch_px < self._gen_min_patch or lap < self._gen_min_lap
                # 模式 A 闸门（T13 第一步，2026-12-05）：补丁里**根本没有脸**时不下结论。
                # 3号 的对照组：真人画面角落/平灰/白噪声/低幅噪声/渐变，判定头给 +3.8~+6.7
                # （全过阈值），加"补丁内再检一次脸"后 5/5 变 not_supported。
                # 他明确要求用"再检脸"这个动作本身，不要用宽高比/亮度代理量
                # （那五个样本都是 1:1、亮度 0~210 都有，代理量分不开）。
                # 只试正立：这里判的是"存在性"，四朝向会显著抬高把噪声框成脸的概率。
                no_face = False
                if not gated:
                    try:
                        no_face = self._patch_has_face(img) is False
                    except Exception as exc:  # noqa: BLE001
                        # 检脸本身出错时不要因此否掉证据，按"有脸"处理并记一笔
                        self.stats.last_error = f"patch facecheck: {exc}"
                    if no_face:
                        self.stats.gen_gate_noface += 1
                    gated = no_face
                # **必须走线程池**：3 号 实测这个头在 CPU EP 上满载 377~800ms（空载 260ms），
                # 在事件循环里同步调会把整条链（含复核 6s 预算）压出队。
                # 超时原定 0.8s（3 号 空载测量：中位 377 / 最差 404ms，留一倍余量）。
                # 2026-12-06 演示对账时发现 0.8s 会误杀：同一台机器上复核器正跑 cascade、
                # 客户端在 10fps 抓帧，判定头实测 493~597ms（r131 正常），而 g233 那批
                # 连续三次 >800ms 被记成"这批没证据"——界面就是"未出结论"。
                # 判定头是并行证据轴，多等 0.4s 不拖主链路（队列里只留最新一批），
                # 所以放宽到 1.2s：既容得下机器被占满，也不至于让"卡死的头"长期占线程。
                # 2026-12-09 16:50：线程 8→2 后墙钟从 ~700ms 变 ~1500ms（3号 的 24/8/4/2 线程实测：
                # 2853/644/815/1526ms），所以预算从 1.2s 抬到 3.0s，否则每批都被判"超时没证据"。
                _gen_timeout = float(os.getenv("SHENYING_GENERATED_TIMEOUT", "3.0"))
                try:
                    g = await asyncio.wait_for(
                        asyncio.to_thread(generated_head.analyze, img), timeout=_gen_timeout
                    ) or {}
                except asyncio.TimeoutError:
                    g = {}
                    print(f"[generated] seq={frm.seq} **超时** >{_gen_timeout:g}s，这批没证据", flush=True)
                if g.get("score") is not None:
                    state = g.get("state")
                    # 分段阈值：按补丁短边取档。档按 lo 升序**全部走一遍、最后一个命中的生效**
                    # （等价于"取满足条件的最大下限档"）。不能命中第一个就 break——200 档一定
                    # 先命中，那样 512px 的大补丁会按小补丁的 +4.0 判。
                    thr = float(generated_head.THR)
                    for _lo, _thr in self._gen_thr_bands:
                        if patch_px >= _lo:
                            thr = _thr
                    if gated:
                        state = "not_supported"
                    face_payload["generated"] = {
                        "score": round(float(g["score"]), 4),
                        "state": state,
                        "thr": round(float(thr), 2),
                        "mode": generated_head.MODE,
                        "patch_px": patch_px,
                        "lap_var": round(lap, 1),
                        "gated": bool(gated),
                        "gate": ("patch_no_face" if no_face else "size" if gated else ""),
                        # 24 §4.1 与 2号 的字段并集要求：这两个由判定头自己给出
                        "latency_ms": round(float(g.get("latency_ms") or 0.0), 1),
                        "head_version": str(getattr(generated_head, "HEAD_VERSION", "") or ""),
                    }
                    self._last_generated = face_payload["generated"]
                    # 命中（且没被闸门挡）→ 记一笔，融合层据此抬到「可疑」。
                    if (not gated) and generated_head.MODE == "enforce" \
                            and float(g["score"]) >= thr:
                        self._gen_alert = {
                            "score": round(float(g["score"]), 4),
                            "t": time.monotonic(),
                            "patch_px": patch_px,
                            "thr": round(float(thr), 2),
                        }
                    # `state` 是判定头按它自己的 THR 给的，`thr` 是分段后的生效阈值，
                    # 两者可以不一致（thr=0.00 时任何正分都叫 suspected）。把"按分段
                    # 阈值到底命中没有"单独打成 band_hit，免得日志自相矛盾。
                    _band_hit = (not gated) and float(g["score"]) >= thr
                    # 闸门括号里必须带量纲：`lap_var` 是在**原生补丁**上量的（`spsl.evidence`，
                    # 128×128 YCrCb）。3号 12-10 实测缩到 224 之后**低约 22%**
                    # （真人 637.8→492.4、生成 1117.3→861.1，合计比值 0.78），
                    # 也就是 `120`(原生) ≈ `94`(224)。不带量纲，别人拿别的口径的数
                    # 来比 120 就会得出"闸门坏了"的错结论。
                    if no_face:
                        _gate_txt = "（闸门：补丁内检不到脸，不下结论）"
                    elif gated:
                        _hit = []
                        if patch_px < self._gen_min_patch:
                            _hit.append(f"patch_px(native)={patch_px} < {self._gen_min_patch:g}")
                        if lap < self._gen_min_lap:
                            _hit.append(f"lap_var(native)={lap:.0f} < {self._gen_min_lap:g}")
                        _gate_txt = "（闸门：" + " / ".join(_hit) + "，不下结论）"
                    else:
                        _gate_txt = ""
                    print(
                        f"[generated] seq={frm.seq} score={g['score']:.4f} "
                        f"state={state} band_hit={'Y' if _band_hit else 'N'} patch_px={patch_px} "
                        f"lap_var={lap:.1f} ms={float(g.get('latency_ms') or 0):.0f} "
                        f"mode={generated_head.MODE} thr={thr:.2f}" + _gate_txt,
                        flush=True,
                    )
            except Exception as exc:          # 证据算不出来不该影响主链路
                self.stats.last_error = f"generated: {exc}"
        # 生成轴现在按时间节流（见 __init__ 的 _gen_every_s），不再按帧计数递减。

        # 拍屏证据：每 6 帧算一次（约 2~3ms），取最近 5 次中位数。**必须用原始分辨率**，
        # 摩尔纹周期只有 2~4px，一旦缩放就没了（见 recapture.flat_hf_ratio 的注释）。
        self._recap_due += 1
        if self._recap_due >= 6:
            self._recap_due = 0
            try:
                ev = recapture.classify_patch(img, self.recap_cfg)
                if ev.get("hfr") is not None:
                    self._recap_hist.append(float(ev["hfr"]))
                if self._recap_hist:
                    hfr = float(statistics.median(self._recap_hist))
                    # 状态一律以 classify_patch 为准：它在未标定时返回 disabled。
                    # 别在这里用 hfr >= screen_hfr 自己判——那样会把 enabled=False 绕过去，
                    # 而 R1 复核已证明 0.37 这条线会把真人 p06（0.410）误判成拍屏。
                    face_payload["recapture"] = {"hfr": round(hfr, 4),
                                                 "state": ev.get("state", "unknown"),
                                                 "n": len(self._recap_hist)}
                    self._last_recap = face_payload["recapture"]
            except Exception as exc:  # 证据算不出来不该影响主链路
                self.stats.last_error = f"recapture: {exc}"

        # 复核结论只在新轮次产出时才投票。这里不再逐帧 fuser.update：
        # 275 帧 / 9 轮复核，每个结论覆盖约 30 帧，逐帧投就是给同一条证据刷 30 票。
        if self.recheck is not None:
            latest = self.recheck.latest()
            if latest is not None and latest.get("p_fake") is not None:
                val = self._smooth_face(latest)
                self._last_spsl = latest.get("spsl")
                # T12：90~130px 的结论只参考，不进融合、不投票、不告警。
                # 依据见 ALARM_MIN_FACE_PX：这段分数是我方复检裁剪插值放大出来的，
                # 真人 113~133px 时能被推到 0.86，直接投票就是拿糊脸给人扣帽子。
                face_px_now = int(meta.get("face_px") or 0)
                if face_px_now and not should_vote(face_px_now):
                    rid = int(latest.get("round_id", 0))
                    if rid not in self._ref_vote_logged:
                        self._ref_vote_logged.add(rid)
                        if len(self._ref_vote_logged) > 200:
                            self._ref_vote_logged.clear()
                        print(
                            f"[vote] 轮次 {rid} 不参与告警：人脸 {face_px_now}px "
                            f"< {ALARM_MIN_FACE_PX}px（参考档，p={val:.3f} 仍显示）",
                            flush=True,
                        )
                    # 参考档的分数也进历史：它是"模型当时怎么说"的事实，
                    # 后面若从 0.3 跳到 0.8，尖峰判据需要这个起点。
                    self._round_hist.append((time.time(), val))
                elif is_spike(list(self._round_hist), val, time.time(),
                              exit_p=float(self.fuser.cfg.exit_p)):
                    # T13：形似"手挡脸/框错位"的单轮跳变 —— 30 秒内判过真人、
                    # 这一轮突然跳上去 0.25 以上，按尖峰处理，不投票。
                    rid = int(latest.get("round_id", 0))
                    self.stats.spike_suppressed += 1
                    print(
                        f"[vote] 轮次 {rid} 尖峰抑制：p={val:.3f}，"
                        f"30s 内有过真人结论且本轮跳升 ≥{SPIKE_MIN_JUMP:.2f}"
                        f"（疑似框错位/手挡脸，本轮不计）",
                        flush=True,
                    )
                    self._round_hist.append((time.time(), val))
                else:
                    self.gate.offer("face", int(latest.get("round_id", 0)),
                                    val, time.time(), quality)
                    self._round_hist.append((time.time(), val))
        self._tick_vote(quality)
        self.stats.latency_ms.append((time.perf_counter() - t0) * 1000)
        return score_message(
            seq=frm.seq, t_ms=frm.t_ms, face=face_payload, fused=self._fused_snapshot(),
            # 人脸回包里也带上音频这一路的当前结论：界面上两路要能同时看到，
            # 只有 audip 帧带 audio 字段会让"双模态"在显示上永远差一拍。
            audio={"p_fake": self._audio_p()},
            recheck=None if self.recheck is None else self.recheck.latest(),
            latency_ms=(time.perf_counter() - t0) * 1000, model=self.chain.analyzer.name,
        )

    # ---------------------------------------------------------------- demo

    def _maybe_demo(self, payload: dict, seq: int) -> None:
        """联调模式：按 payload 长度做一个确定的伪随机分数，让 UI/告警逻辑可以先跑通。

        日志与下行都带 [DEMO] 标记，避免任何人误以为是真模型输出。
        """
        if not self.demo or payload.get("p_fake") is not None:
            return
        seed = hashlib.md5(f"{self.sid}:{seq}:{len(str(payload))}".encode()).digest()
        payload["p_fake"] = round(seed[0] / 255.0, 4)
        payload["conf"] = 0.5
        payload["note"] = "[DEMO] 假分数，仅用于联调"

    def summary(self) -> dict:
        snap = self.stats.snapshot()
        # 首警打点（2号 18:40）：没有发生过就是 None——"没有告警"与"0 毫秒就告警"
        # 是两件事，压成 0 会让 p50 看起来像系统一开会就报警。
        snap["first_alarm_ms"] = self.first_alarm_ms
        snap["first_frame_high_ms"] = self.first_frame_high_ms
        if self.recheck is not None:
            snap["recheck"] = self.recheck.stats.snapshot()
        if self.audio_recheck is not None:
            snap["audio_recheck"] = self.audio_recheck.stats.snapshot()
        # 2026-12-09 18:45（2号）：live 与 recent 行都要能读到"这一路现在是什么结论"。
        # 原来只有账本有 level，页面要拿它跟自己的色带对账就得另走一条路。
        # 只加字段、不改 `grades`；空串表示"这一路还没出结论"，不是 low。
        snap["level"] = str((self._last_fused or {}).get("level") or "")
        snap["p"] = (self._last_fused or {}).get("ema")
        # 2026-12-09 18:10：单值原因在这里算一次，账本/`/api/sessions`/`fused` 三处共用。
        # 之前只有 live 行和 fused 有，会话一关就查不到"为什么没结论"了。
        # 2026-12-12 20:30：**必须在 level/p 之后算**——`degraded` 的判据要读 `level`，
        # 先算会变成"已经 high 了还报 degraded"（2号 彩排现场就撞到 live 行
        # `reason=degraded` 而 `level=high`，两栏自相矛盾）。
        snap["reason"] = reason_of(snap)
        return snap

    def close(self) -> None:
        """会话结束：有状态后端要清自己的时序窗口，否则下一个会话会吃到上一场的帧。"""
        fn = getattr(self.chain.analyzer, "reset", None)
        if callable(fn):
            try:
                fn(self.sid)
            except TypeError:
                try:
                    fn()
                except Exception:  # noqa: BLE001
                    pass
            except Exception:  # noqa: BLE001
                pass
        # 复核器的常驻线程要一起收掉：会话关掉后它不该还在算上一段画面。
        # （audio 的 _task 取消只是历史兼容分支，B-4 之后两边都走 worker.stop()。）
        for name in ("recheck", "audio_recheck"):
            rk = getattr(self, name, None)
            fn = getattr(rk, "stop", None)
            if callable(fn):
                try:
                    fn()
                except Exception:  # noqa: BLE001
                    pass
        task = getattr(self.audio_recheck, "_task", None) if self.audio_recheck else None
        if task is not None and not task.done():
            try:
                task.cancel()
            except Exception:  # noqa: BLE001
                pass
