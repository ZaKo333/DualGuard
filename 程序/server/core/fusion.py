"""双模态融合与告警状态机。

设计要点（方案文档 v0.2）：
- 单帧偶发误判不能弹窗，"抓到"要连续命中；"解除"要更低阈值 + 滞后，
  否则模型在 0.79/0.81 之间抖动会让 UI 疯狂闪烁。
- 灰区不报警也不判真，只维持现状——诚实地说"拿不准"。
- 冷却期内不重复弹窗，但内部状态继续推进。
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class FusionConfig:
    ema_alpha: float = 0.35
    enter_p: float = 0.80
    exit_p: float = 0.55
    enter_hits: int = 3
    cooldown_s: float = 10.0
    # 人脸证据更"硬"（融合边界/纹理是生成器的硬伤），音频更容易被降噪、
    # 网络抖动、外放回声污染，所以压到 0.7/0.3。改这个要同步文档里的表格。
    face_weight: float = 0.7
    audio_weight: float = 0.3
    # 音频单独"定案"的门槛，比人脸高得多。理由（2026-11-30 真实会议实测）：
    # 同一个模型在干净数据上真人给 0.008，换到会议链路（H.264 + 回环 + 编码）真人却给
    # 0.90~0.97——这是域失配，不是"这个人像 AI"。所以音频只有 ≥0.98 才允许当证据用，
    # 0.90~0.97 一律按"低置信"处理：界面照样显示分数，但不参与融合、不推动告警。
    audio_ai_threshold: float = 0.98
    # 画面静止多久算"非实时"。真人摄像头永远有传感器噪声，帧间差不会贴着 0；
    # AI 图冒充摄像头、截图回放、冻结帧的共同特征就是完全不动。
    # 这是物理事实，不依赖模型，所以单独成一条判决轴（live），不混进 p_fake。
    static_limit_s: float = 3.0
    # 强证据快通道（2026-12-02 首警实测后加）：单批复核给出 p >= strong_p 时，这一票
    # 算 strong_extra+1 次命中。理由：need_hits 只在"复核出新结论"时 +1，而复核节奏是
    # interval_s=8.0（为压 CPU 从 3.0 抬上来的），所以 need_hits=4 意味着
    # 6.3s + 3×8s ≈ 30s（实测 41s，中间还断档一次）才弹窗。真样本 p 的上界实测 0.782，
    # 0.93 与之留了 0.15 的余量，因此"一眼假"的证据不该和 0.75 的弱证据排同样长的队。
    # 置 strong_extra=0 即可完全关掉，行为回到 2026-12-02 之前。
    strong_p: float = 0.93
    strong_extra: int = 1


@dataclass
class FusionState:
    ema: float | None = None
    hits: int = 0
    alerted: bool = False
    last_alert_t: float = 0.0
    level: str = "unknown"  # unknown | low | grey | high
    static_alerted: bool = False
    history: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "level": self.level,
            "ema": None if self.ema is None else round(self.ema, 4),
            "hits": self.hits,
            "alerted": self.alerted,
        }


class Fuser:
    def __init__(self, cfg: FusionConfig | None = None):
        self.cfg = cfg or FusionConfig()
        self.st = FusionState()

    def update(
        self,
        face_p: float | None,
        audio_p: float | None,
        now: float,
        quality: dict | None = None,
        static_s: float = 0.0,
    ) -> tuple[dict, bool]:
        """返回 (融合结果 dict, 是否应当触发告警)。

        两路都缺失 → 维持 unknown，不猜。
        只有一路 → 用那一路，并在结果里标明 single_modal=True，让 UI 说明依据。
        `quality` 是退化估计（`server.core.degradation.estimate` 的输出）：对端开了
        美颜/降噪时，人脸分数本身不可信，这里按 `factor` 把分数往 0.5 拉，并把
        依据记进结果，界面据此显示"证据不足"而不是照常报高危。
        `static_s` 是客户端量的"画面连续静止秒数"，超过 `static_limit_s` 直接判非实时；
        这条与 p_fake 无关，属于独立的判决轴（live），见返回里的 `live` 字段。
        """
        factor = 1.0
        grade = 0
        if quality:
            try:
                factor = float(quality.get("factor", 1.0))
                grade = int(quality.get("grade", 0))
            except (TypeError, ValueError):
                factor, grade = 1.0, 0
        # 只收缩「人脸」这一路：退化是对画面说的，音频有自己的降噪问题（另算）
        # 收缩是就地改 face_p，所以先留一份原始分给下面的强证据快通道用。
        face_raw = face_p
        if face_p is not None and factor < 1.0:
            face_p = 0.5 + (float(face_p) - 0.5) * factor

        static = float(static_s or 0.0) >= self.cfg.static_limit_s
        # 复位放在最前面：下面几条路径都可能提前 return（比如"无分数、也不静止"），
        # 复位若写在末尾，画面恢复流动那一条永远走不到，静止告警就只响一辈子一次。
        if not static and float(static_s or 0.0) < self.cfg.static_limit_s * 0.5:
            self.st.static_alerted = False

        src = {"face": face_p, "audio": audio_p}
        # 音频低于"定案门槛"时不算证据：会议链路的域失配会让真人拿到 0.9+，
        # 把它塞进加权平均等于用环境噪声指控人。分数仍然原样回给界面显示。
        audio_weak = audio_p is not None and float(audio_p) < self.cfg.audio_ai_threshold
        if audio_weak:
            src["audio"] = None
        present = {k: v for k, v in src.items() if v is not None}
        if not present and not static:
            self.st.level = "unknown"
            # 措辞：走到这里说明这一帧**收到了**，只是两路都没给出可用分数。
            # 原文案"两路均未接入"会被现场追问"到底连上没有"（实测 live 会话
            # face_frames=493、帧一直在来，只是 patch_px_median=89 人脸太小）。
            return {
                "state": "insufficient",
                "basis": [],
                "reason": "no_usable_score",
                "note": "已接入画面，但这一帧两路都没给出可用分数（人脸过小或语音未达定案门槛），暂不下结论",
            }, False

        if not present:
            # 只有"画面静止"这一条证据：分数无所谓，结论照样给
            out = {
                "state": "gated" if not self.st.static_alerted else "ok",
                "ema": None,
                "level": "high",
                "basis": ["static"],
                "single_modal": True,
                "hits": 0,
                "need_hits": self.cfg.enter_hits,
                "live": "static",
                "live_note": f"画面静止 {float(static_s):.1f}s，非实时采集",
                "static_s": round(float(static_s), 2),
            }
            alert = not self.st.static_alerted
            self.st.static_alerted = True
            self.st.level = "high"
            return out, alert

        # 缺一路时给另一路降权：单模态结论不足以支撑红色告警
        if len(present) == 1:
            (k, v), = present.items()
            fused = 0.9 * v  # 单路最多推到 0.9，不进 0.8+ 的高危区需连续命中也更难
            basis = [k]
            single = True
        else:
            # 加权平均：人脸伪造证据更"硬"（纹理/边界），音频更容易被噪声污染。
            # 权重按实测压到 0.7/0.3（原来是 0.6/0.4，音频误报偏多）。
            fused = self.cfg.face_weight * float(face_p) + self.cfg.audio_weight * float(audio_p)
            basis = ["face", "audio"]
            single = False

        a = self.cfg.ema_alpha
        self.st.ema = fused if self.st.ema is None else a * fused + (1 - a) * self.st.ema

        # 退化联动：画面被重度磨皮/降噪时，同一个 0.82 的含义比清晰画面下弱得多。
        # 只把分数往 0.5 拉还不够——音频那一路可能在把它顶回 0.8 以上，所以再加
        # 一道"多命中一次"的门槛。宁可晚一拍报警，也不要拿被抹平的证据去指控人。
        need_hits = self.cfg.enter_hits

        alert = False
        if self.st.ema >= self.cfg.enter_p:
            # 强证据快通道：这一票本身就够硬（上游原分 >= strong_p），多记几次命中。
            # 注意用 face_raw（收缩前），face_p 此时已经被退化档往 0.5 拉过了。
            extra = 0
            if self.cfg.strong_extra > 0 and face_raw is not None:
                try:
                    if float(face_raw) >= self.cfg.strong_p:
                        extra = int(self.cfg.strong_extra)
                except (TypeError, ValueError):
                    extra = 0
            self.st.hits += 1 + extra
            self.st.level = "high"
            if self.st.hits >= need_hits and not self.st.alerted:
                if now - self.st.last_alert_t >= self.cfg.cooldown_s:
                    alert = True
                    self.st.alerted = True
                    self.st.last_alert_t = now
        elif self.st.ema < self.cfg.exit_p:
            self.st.hits = 0
            self.st.alerted = False
            self.st.level = "low"
        else:
            self.st.level = "grey"  # 灰区：不报警、不判真，维持现状

        out = {
            "state": "gated" if alert else ("watching" if self.st.level == "high" else "ok"),
            "ema": round(self.st.ema, 4),
            "level": self.st.level,
            "basis": basis,
            "single_modal": single,
            "hits": self.st.hits,
            "need_hits": need_hits,
            "live": "static" if static else "live",
            "static_s": round(float(static_s or 0.0), 2),
            # 门槛随结论一起下发：客户端要用它解释"为什么这分数没告警"。
            # 曾经界面写死 0.80、代码是 0.70，现场自相矛盾（2026-12-04）。
            "enter_p": round(float(self.cfg.enter_p), 3),
            "exit_p": round(float(self.cfg.exit_p), 3),
        }
        if static:
            # 非实时是独立判决：分数可以低，画面却在原地不动，那这段视频本身就不可信。
            # 用边沿触发（静止→首次告警一次），恢复流动后才复位。
            out["level"] = "high"
            out["live_note"] = f"画面静止 {float(static_s):.1f}s，非实时采集"
            out["note"] = "检测到画面静止：对方画面不是实时采集（静态图/回放/冻结帧）"
            if not self.st.static_alerted:
                alert = True
                self.st.static_alerted = True
        if grade:
            # 界面上要能说清"为什么这次不像之前那么确信"
            out["degraded"] = {"grade": grade, "factor": round(factor, 3),
                               "name": (quality or {}).get("name", "")}
        if grade >= 2:
            # 2026-12-01 起不再把它当"证据不足"：实测"糊"本身会被 GenD 读成"合成"，
            # 一边被糊带偏、一边又因为糊把分数折掉，等于同一件事罚两次。
            # 现在只标 soft（提示项），结论仍由特征检测主导；用户拍板"糊≠假"。
            out["evidence"] = "soft"
            out["note"] = "画面偏软（已做轻度锐化），结论仍以特征检测为主"
        if audio_weak:
            # 让界面能说清"这个音频分我看到了，但没拿它定案"
            out["audio_weak"] = True
            out["audio_weak_note"] = (
                f"音频 p={float(audio_p):.3f} < {self.cfg.audio_ai_threshold:.2f}，"
                "属会议链路噪声区，未参与判定"
            )
        return out, alert


@dataclass
class VoteGate:
    """把异步复核结论折成"每轮一票"的融合事件。

    为什么需要它：`Fuser` 的 EMA 与 `enter_hits` 假设证据是**帧独立**的，而复核是
    批量异步推理——人脸 3s 一轮、音频 6s 一轮，客户端 12fps 送帧。若把同一个复核
    结论逐帧塞进去，一条证据会被刷几十次，`enter_hits=3` 在一秒内就"连续命中"，
    告警节奏变成帧率节奏，可信度是假的（275 帧 / 9 轮复核，每个结论覆盖约 30 帧）。

    做法：
    - 每路只接受**新 round_id** 的结论；同一轮次重复投递直接丢弃；
    - 新结论到来后等 `window_s`，让另一路的新结论能并进同一票（否则人脸 3s、音频
      6s，双模态永远凑不齐，只剩单模态打折）；
    - 到点一次性投票，票里两路各自的值最多用一次。
    """

    window_s: float = 1.0
    # 每路各自的等待时长。人脸 3s 一轮、音频 6s 一轮，如果两路都只等 1s，那么
    # 先到的那一路会在 1s 后自己开票走掉，另一路永远赶不上——实测 4 票全单模态。
    # 让慢的那一路多等一会儿（4s ≈ 一个「人脸轮次 + 余量」），两路才有机会同票。
    holds: dict[str, float] | None = None

    def __post_init__(self) -> None:
        self.window_s = max(0.0, float(self.window_s))
        self._pending: dict[str, dict] = {}
        self._voted: dict[str, int] = {}

    def offer(self, channel: str, round_id: int, value: float | None,
              now: float, quality: dict | None = None) -> bool:
        """收下一条新证据。已经投过票或已经在待投队列里的同一轮次会被拒绝。"""
        try:
            rid = int(round_id)
        except (TypeError, ValueError):
            return False
        if value is None:
            return False
        if rid <= self._voted.get(channel, 0):
            return False
        if self._pending.get(channel, {}).get("round_id") == rid:
            return False
        self._pending[channel] = {"round_id": rid, "p": float(value),
                                 "t": float(now), "quality": quality}
        return True

    def due(self, now: float) -> bool:
        """两路都攒到新证据就立刻投，只有一路就按该路的等待时长到点再投。

        **为什么要"两路齐了就提前"（2026-11-29 真机翻车）**：人脸复核 3s 一轮、
        音频复核 6s 一轮，各自到点的时间几乎不会重合。按"最早一条等满 1s"取票时，
        实测 10 票全是单模态——另一路的新结论往往差半秒才到，等它到时这一票早投出去了，
        融合就永远只剩 0.9 折的那一路。改成"第二路一到就开票"，票里才有两路的值。
        """
        if not self._pending:
            return False
        if len(self._pending) >= 2:
            return True
        for ch, item in self._pending.items():
            hold = (self.holds or {}).get(ch, self.window_s)
            if (now - item["t"]) >= hold:
                return True
        return False

    def take(self) -> dict | None:
        """取出待投的一票并记账；没有待投内容返回 None。"""
        if not self._pending:
            return None
        face = self._pending.pop("face", None)
        audio = self._pending.pop("audio", None)
        if face is None and audio is None:
            self._pending.clear()
            return None
        for ch, item in (("face", face), ("audio", audio)):
            if item is not None:
                self._voted[ch] = item["round_id"]
        return {
            "face": None if face is None else face["p"],
            "audio": None if audio is None else audio["p"],
            "quality": None if face is None else face.get("quality"),
            "rounds": {"face": None if face is None else face["round_id"],
                       "audio": None if audio is None else audio["round_id"]},
        }

    def state(self) -> dict:
        return {
            "window_s": self.window_s,
            "pending": sorted(self._pending),
            "voted": dict(self._voted),
        }

    def has_pending(self) -> bool:
        """有没有"还没投票"的新证据。静止判决要在没有新证据时也能出结论，
        所以需要这个查询——否则 `due()` 一直 False，静止永远走不到融合。"""
        return bool(self._pending)
