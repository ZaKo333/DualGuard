# -*- coding: utf-8 -*-
"""桌宠设置对象（`/api/pet/settings` 的唯一实现，契约见 设计与开发文档\\47）。

为什么单独一个模块：
    · 服务端要读写它（GET/PUT），球要**每 3 秒读同一份文件**（5号：球只读不写）
    · 两边必须用同一套默认值与合法域，否则"页面写的 0.875、球画的是 56px"这种
      对不齐会变成长期 bug
    · 落盘要原子（先 .tmp 再 replace），坏文件不能让服务起不来

存储：`%LOCALAPPDATA%\\ShenYingGuard\\pet_settings.json`（与 consent.json 同目录）
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

VERSION = 1

# 三档球径（2号 16:20 拍板：不做连续滑块，连续值两边对不齐）
BALL_SCALES = (0.75, 0.875, 1.0)
BALL_PX = {0.75: 48, 0.875: 56, 1.0: 64}

LEVEL_FILTERS = ("all", "warn_danger", "danger_only")

MIN_DBFS_RANGE = (0.20, 0.80)

DEFAULTS: dict[str, Any] = {
    "version": VERSION,
    "listen_enabled": True,
    "min_speech_dbfs": 0.35,
    "level_filter": "warn_danger",
    "ball_scale": 0.875,
    # 会议门控：false = 一直听（演示采媒体播放器/网页时用）
    "gate_enabled": True,
}


def is_silent(level: str, level_filter: str) -> bool:
    """这一条事件要不要"只记录不播报"（2号 13:25：level_filter 的语义就是这个）。

    · `all`          全播
    · `warn_danger`  只播 warn / danger，info（在听、听到了、没结论）留痕不弹
    · `danger_only`  只播 danger

    注意这是**播报开关，不是判定开关**：事件照样进 `/ws/pet` 与 history，
    只是带上 `silent: true`，前端据此不弹气泡、不抖球。
    """
    lv = (level or "").strip().lower()
    lf = level_filter if level_filter in LEVEL_FILTERS else "all"
    if lf == "warn_danger":
        return lv not in ("warn", "danger")
    if lf == "danger_only":
        return lv != "danger"
    return False


def app_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(base) / "ShenYingGuard"


def settings_path() -> Path:
    return app_dir() / "pet_settings.json"


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def normalize(raw: dict | None) -> dict:
    """把任意输入**补齐**成合法对象（不整份丢弃，见 47 §四）。"""
    out = dict(DEFAULTS)
    if isinstance(raw, dict):
        out.update({k: v for k, v in raw.items() if k in DEFAULTS})
    try:
        out["version"] = int(out.get("version") or VERSION)
    except Exception:  # noqa: BLE001
        out["version"] = VERSION
    out["listen_enabled"] = bool(out.get("listen_enabled", True))
    out["gate_enabled"] = bool(out.get("gate_enabled", True))

    try:
        dbfs = float(out.get("min_speech_dbfs", DEFAULTS["min_speech_dbfs"]))
    except Exception:  # noqa: BLE001
        dbfs = DEFAULTS["min_speech_dbfs"]
    # 命名债（2号 13:25 指出）：这个键叫 min_speech_dbfs，但值是 **VAD 概率**（0~1），
    # 不是 dBFS。契约已下发到前端，改名要两边同时动，赛前不动；桌宠按"概率"用它。
    out["min_speech_dbfs"] = round(_clamp(dbfs, *MIN_DBFS_RANGE), 2)

    lf = str(out.get("level_filter") or DEFAULTS["level_filter"])
    out["level_filter"] = lf if lf in LEVEL_FILTERS else DEFAULTS["level_filter"]

    try:
        bs = float(out.get("ball_scale", DEFAULTS["ball_scale"]))
    except Exception:  # noqa: BLE001
        bs = DEFAULTS["ball_scale"]
    out["ball_scale"] = bs if bs in BALL_SCALES else DEFAULTS["ball_scale"]
    return out


def validate_strict(raw: dict) -> tuple[dict, str | None]:
    """PUT 用：越界**回 400**而不是静默夹取（页面要能看出自己传错了）。

    `min_speech_dbfs` 是例外——47 §三 明确要求"夹到 [0.20,0.80]"，所以它夹、不报错。
    """
    if not isinstance(raw, dict):
        return DEFAULTS.copy(), "请求体必须是对象"
    if "level_filter" in raw and raw["level_filter"] not in LEVEL_FILTERS:
        return normalize(raw), f"level_filter 只能是 {list(LEVEL_FILTERS)}"
    if "ball_scale" in raw:
        try:
            bs = float(raw["ball_scale"])
        except Exception:  # noqa: BLE001
            return normalize(raw), "ball_scale 必须是数字"
        if bs not in BALL_SCALES:
            return normalize(raw), f"ball_scale 只能是 {list(BALL_SCALES)}"
    return normalize(raw), None


def load() -> dict:
    p = settings_path()
    if not p.is_file():
        obj = dict(DEFAULTS)
        save(obj)          # 47 §三：文件不存在时返回默认值并顺手落盘
        return obj
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except Exception:      # noqa: BLE001
        # 坏文件：备份成 .bad，用默认值继续，不让服务起不来
        try:
            p.replace(p.with_suffix(".bad"))
        except Exception:  # noqa: BLE001
            pass
        obj = dict(DEFAULTS)
        save(obj)
        return obj
    return normalize(raw)


def save(obj: dict) -> Path:
    p = settings_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, p)     # 原子替换，断电也不会留下半个文件
    return p
