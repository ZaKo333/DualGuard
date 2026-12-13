# -*- coding: utf-8 -*-
"""桌宠事件的汇聚点：`PetEvent` 从这里出去给前端。

## 为什么放在服务端而不是桌宠进程里

桌宠（麦克风 + VAD + ASR + 三条规则）跑在用户机器的桌宠进程里；前端（5号的玻璃球）
要么是 WebView、要么是独立的 Electron 页面，它不该直接去连桌宠进程——那样桌宠一重启
前端就断，还得两边约定端口。

所以：**桌宠 POST 事件 → 服务端记住最新的 + 一段历史 → 前端订阅**。
好处是前端只需要认识 8000 一个地址，跟现有的 `/ws/view` 同一套鉴权与习惯。

## 三条约定

1. **最新一份状态永远拿得到**：新连接一进来先收 `latest`，不用等下一次事件
   （桌宠可能安静很久——"待机"本身就是一种正常状态）。
2. **不存原始音频、不存转写全文以外的任何东西**：历史只留最近 50 条，重启即清。
   音频留在桌宠进程内存里，落盘只在 P1 那条调试路径上（要显式开）。
3. **过期不撒谎**：`age_s` 超过 30 秒，`snapshot()` 里 `stale=True`。
   前端据此可以把球画回"待机"，而不是让一条两小时前的"疑似诈骗"一直红着。
"""

from __future__ import annotations

import time
from collections import deque
from typing import Any, Callable

# 2026-12-08 11:05 2号 拍板：30 → 60 秒。
# 理由（他的原话）：演示时"球自己变灰"比"回包晚 30 秒"更难解释。
# 代价：桌宠真的死掉时，球会红/黄多挂 30 秒才回待机 —— 演示场景里这个代价可以接受，
# 生产场景要改回来（那时"及时回落"比"少闪一下"重要）。
STALE_S = 600.0   # 10 分钟无新事件才算 stale（47 §三 定的；原来是 60s，太容易闪"无新事件"）
# 2026-12-13 16:0x：50 → 200。历史回看页的「导出 txt」一次取 200 条（`petHistoryRaw(200)`），
# 而缓存只有 50 条 ⇒ 导出文件里那句"共 N 条"其实是"只剩 50 条"，长会话会静默丢老记录。
# 200 条 × 每条约 6 秒 ≈ 20 分钟，够一次演示 + 复盘；再多就该落盘，不该塞内存。
# 真丢过数据时 `dropped` 会非零，接口把它一起返回，页面可以说清"这不是全部"。
HISTORY = 200
HISTORY_DEFAULT_N = 20   # `/api/pet/history` 不传 n 时的默认条数（老行为，别改）

VALID_STATUS = ("idle", "listening", "thinking", "alert", "educate", "error")
# 气泡边框颜色直接跟这个走（2号 10:20 的提醒）：只有三档，多一个都不行。
VALID_LEVEL = ("info", "warn", "danger")
_LEVEL_BY_STATUS = {"alert": "warn", "error": "warn"}


class PetHub:
    """最新状态 + 环形历史 + 变更回调。线程安全靠"只在事件循环里改"这条约定。"""

    def __init__(self, history: int = HISTORY, stale_s: float = STALE_S) -> None:
        self._latest: dict | None = None
        self._at: float = 0.0
        self._hist: deque[dict] = deque(maxlen=history)
        # 被环形缓存挤掉的条数（只增不减）。导出要如实说"这是不是全部"，不能拿 len(_hist) 冒充。
        self._dropped = 0
        self._stale_s = stale_s
        # 2026-12-11：桌宠页「召唤桌宠」发的事件带 act=summon。事件是一条覆盖一条的，
        # 召唤刚发出去就会被桌宠下一次心跳冲掉，球那边 0.7 秒轮询根本看不见。
        # 所以这里单独记一个只增不减的计数，state 里一直带着，球按"看到更大的值"才召回。
        self._summon_seq = 0
        # 同理，桌宠页「让它播报一句」推的文本也活不过一次心跳：手工事件刚落库，
        # 桌宠 1 秒内就把 state.message 换成"当前不在会议里…"，球 0.7 秒轮询看到
        # 的已经不是那句话了。所以播报单独存一份带序号的待播队列。
        self._speak_seq = 0
        self._speak: dict | None = None
        self._listeners: list[Callable[[dict], Any]] = []

    # ---- 写入 -------------------------------------------------------
    def update(self, event: dict) -> dict:
        """桌宠推一条事件。返回存下来的那条（补了 received_at）。"""
        if not isinstance(event, dict):
            raise TypeError("event 必须是 dict")
        status = str(event.get("status") or "").strip()
        if status not in VALID_STATUS:
            # 六态是契约（2号 定的"不扩充"）。写错了就退回 idle 并记 reason，
            # 而不是抛异常把桌宠的推送线程搞崩。
            event = dict(event)
            event["status"] = "idle"
            event["reason"] = f"非法 status: {status or '(空)'}"
        rec = dict(event)
        # message_level 也照 status 那样兜一层：非法值不让它流到前端。
        # 前端的边框颜色直接吃这个字段，一个 "critical" 就能画出"红球配琥珀边"。
        lvl = str(rec.get("message_level") or "").strip().lower()
        if lvl not in VALID_LEVEL:
            fixed = _LEVEL_BY_STATUS.get(str(rec.get("status") or ""), "info")
            rec["message_level"] = fixed
            rec["level_fixed"] = f"非法 message_level: {lvl or '(空)'} → {fixed}"
        else:
            rec["message_level"] = lvl          # 归一大小写/空白（"DANGER" → "danger"）
        # 桌宠页「召唤桌宠 / 让它播报一句」推的是手工事件，只带 status/message，
        # 会把上一份里的会议状态、门控、音频设备一起冲掉 → 页面立刻变成"会议状态未上报"。
        # 这几个字段是"环境描述"，手工事件没有新说法就沿用上一份。
        # 只对**手工事件**（召唤/播报）沿用上一份的环境描述：它们本来就不带会议/门控字段，
        # 沿用是为了别把页面上的会议状态冲成"未上报"。普通事件不带 meeting 就说明它不知道，
        # 不能替它编一个（test_pet_hub 里有断言钉着这条）。
        act = str(rec.get("act") or "").strip().lower()
        if self._latest and act in ("summon", "speak"):
            for k in ("meeting", "gate", "audio_source", "audio_device", "silent"):
                if k not in rec and k in self._latest:
                    rec[k] = self._latest[k]
        rec["received_at"] = time.time()
        if act == "summon":
            self._summon_seq += 1
        elif act == "speak":
            self._speak_seq += 1
            self._speak = {"text": str(rec.get("message") or "")[:60],
                           "level": rec.get("message_level") or "info",
                           "seq": self._speak_seq,
                           "at": rec["received_at"]}
        self._latest = rec
        self._at = rec["received_at"]
        if self._hist.maxlen is not None and len(self._hist) >= self._hist.maxlen:
            self._dropped += 1      # 这条会把最老的一条挤出去
        self._hist.append(rec)
        for cb in list(self._listeners):
            try:
                cb(rec)
            except Exception:  # noqa: BLE001 - 某个订阅者坏了不能影响别人
                pass
        return rec

    def on_update(self, cb: Callable[[dict], Any]) -> None:
        self._listeners.append(cb)

    # ---- 读取 -------------------------------------------------------
    def snapshot(self, now: float | None = None) -> dict:
        now = now if now is not None else time.time()
        if not self._latest:
            return {"status": "idle", "message": "还没听到声音", "message_level": "info",
                    "evidence": {}, "age_s": None, "stale": True, "history": 0,
                    "history_dropped": self._dropped}
        age = max(0.0, now - self._at)
        out = dict(self._latest)
        out["summon_seq"] = self._summon_seq
        out["speak_seq"] = self._speak_seq
        if self._speak:
            out["speak"] = dict(self._speak)
        out["age_s"] = round(age, 1)
        out["stale"] = age > self._stale_s
        out["history"] = len(self._hist)
        out["history_dropped"] = self._dropped
        if out["stale"]:
            # 过期就不要再把"疑似诈骗"顶在脸上
            out["message"] = "暂时没在听"
            out["message_level"] = "info"
            out["status"] = "idle"
        return out

    def history(self, n: int = 20) -> list[dict]:
        return list(self._hist)[-max(1, n):]

    @property
    def history_cap(self) -> int:
        """环形缓存上限。导出要拿它跟 `history_dropped` 一起判断"是不是全的"。"""
        return int(self._hist.maxlen or 0)

    @property
    def history_dropped(self) -> int:
        """被挤出缓存的条数。>0 就说明这段历史已经不完整。"""
        return int(self._dropped)

    def reset(self) -> None:
        self._latest = None
        self._at = 0.0
        self._hist.clear()
        self._dropped = 0
