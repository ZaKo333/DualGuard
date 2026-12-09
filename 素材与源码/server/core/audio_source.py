"""回环 / 麦克风自动换源的状态机（P0-a / P0-b / P0-c）。

为什么单独抽一层：真正的验收要"会议内 vs 会议外 + 静音多久 + 试听成没成"
这些组合，跑真机得把腾讯会议开开关关，十几分钟也就能验一条；抽成纯状态机
之后可以用假时钟把全部组合跑完，`mic_cue` 只剩"喂电平、照结果换设备"。

三条规则（2号 2026-12-09 10:58 指派，原文见信箱「指派确认」）：
  P0-a 静音 6 秒要切之前先看 `in_meeting()`：**会议里不切**（对方说话时回环必然
       有声，静音 6 秒大概率是"对方还在听"），会议外允许切（没人听，切麦克风
       才听得到现场）。
  P0-b 切到麦克风后 15 秒试听回环 2 秒：有电平就切回去，并记 30 秒冷却防来回跳。
       代价远小于"耳机 + 对方只走回环"时永久聋掉。
  P0-c `--source loopback` 永不切麦克风、`--source mic` 永不试听回环，只有
       `auto` 两条都走。
"""

from __future__ import annotations

SILENCE_SWITCH_S = 6.0
PROBE_AFTER_S = 15.0
PROBE_WINDOW_S = 2.0
COOLDOWN_S = 30.0
# 试听失败后的重试间隔：试听的代价是"这两秒在听回环"，失败重试太勤会把时间
# 浪费在没声音的回环上（实测 15 秒一轮 → 2 分钟跳 7 次，日志刷得看不懂）。
FAILED_PROBE_RETRY_S = 45.0

LOOPBACK = "loopback"
MIC = "mic"


class SourceSwitcher:
    """喂电平 → 出"要不要换源"。

    `feed()` 每来一块音频调一次（10ms 级），必须是纯内存计算。
    时间一律由调用方给（`now`），这样测试可以用假时钟。
    """

    def __init__(
        self,
        source: str = "auto",
        *,
        silence_switch_s: float = SILENCE_SWITCH_S,
        probe_after_s: float = PROBE_AFTER_S,
        probe_window_s: float = PROBE_WINDOW_S,
        cooldown_s: float = COOLDOWN_S,
        now: float = 0.0,
    ) -> None:
        self.auto = source == "auto"
        self.current = LOOPBACK if source in ("auto", LOOPBACK) else MIC
        self.silence_switch_s = silence_switch_s
        self.probe_after_s = probe_after_s
        self.probe_window_s = probe_window_s
        self.cooldown_s = cooldown_s

        self.voiced_at = now
        self.probe_at = 0.0      # 到点了去试听回环
        self.probe_until = 0.0   # 正在试听的截止时刻
        self.cooldown_until = 0.0
        self.last_note = ""      # 最近一次"为什么没换"的说明，给日志用
        self._next_probe_s: float | None = None   # 这一次 apply() 用哪个重试间隔

    # ------------------------------------------------------------------ 查询
    def state(self, now: float) -> dict:
        return {
            "audio_source": self.current,
            "auto": self.auto,
            "probe_in_s": round(self.probe_at - now, 1) if self.probe_at else None,
            "probe_active": bool(self.probe_until),
            "cooldown_in_s": round(self.cooldown_until - now, 1),
            "note": self.last_note,
        }

    # ------------------------------------------------------------------ 主入口
    def feed(self, loud: bool, now: float, in_meeting: bool) -> tuple[str | None, str]:
        """返回 `(目标源 或 None, 原因)`；None 表示这次不动。"""
        # 试听窗口过了还是没声音 → 回麦克风（P0-b 的反向分支）
        if self.probe_until and now > self.probe_until:
            self.probe_until = 0.0
            self.cooldown_until = now + self.cooldown_s
            if in_meeting:
                # P0-d：会议里回麦克风等于听不到对方。留在回环等对方开口，
                # 真正的"该回麦克风"由下一次会议外的静音判定来做。
                self.last_note = "会议里试听没声音，留在回环"
                return None, ""
            self.last_note = "试听没声音，回麦克风"
            self._next_probe_s = FAILED_PROBE_RETRY_S
            return MIC, "probe_failed"

        # P0-b 正向：到点就试听。**排在"有没有人在说话"之前**——定时的意义就是
        # 不依赖静音；放在后面的话，只要有人一直说，回环就永远试不上。
        if (self.current == MIC and self.probe_at and now >= self.probe_at
                and now >= self.cooldown_until):
            self.probe_at = 0.0
            self.last_note = "试听回环"
            return LOOPBACK, "probe_loopback"

        if loud:
            self.voiced_at = now
            if self.probe_until and now <= self.probe_until:
                # P0-b：试听期听到声音 → 确认回环可用，取消再切回麦克风
                self.probe_until = 0.0
                self.cooldown_until = now + self.cooldown_s
                self.last_note = "试听回环保留"
            return None, ""

        if not self.auto:
            return None, ""  # P0-c：显式源一条道走到底

        if self.current == LOOPBACK:
            if now - self.voiced_at <= self.silence_switch_s:
                return None, ""
            if in_meeting:
                # P0-a：会议里静音 ≠ 该切，重置计时避免每块都判一次
                self.voiced_at = now
                self.last_note = "会议内，静音不切"
                return None, ""
            self.last_note = "会议外静音 6 秒，切麦克风"
            return MIC, "silence_outside_meeting"

        return None, ""

    # ------------------------------------------------------------------ 落地
    def apply(self, target: str, now: float) -> None:
        """调用方真换了设备之后调这里，把计时排上。"""
        target = LOOPBACK if target == LOOPBACK else MIC
        self.current = target
        self.voiced_at = now
        if target == MIC:
            # 试听失败的重试间隔比首次试听长（P0-d），避免每 17 秒来回跳
            gap = self._next_probe_s if self._next_probe_s is not None else self.probe_after_s
            self._next_probe_s = None
            self.probe_at = now + gap
            self.probe_until = 0.0
        else:
            self.probe_at = 0.0
            self.probe_until = now + self.probe_window_s
