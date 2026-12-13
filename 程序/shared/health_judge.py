"""自检判红口径 —— 给 `check_env.py` / `launch_all.py::check()` 共用，别两套各写一份。

为什么单独一个模块
----------------
第七轮三方测试（12-13）里三个现场问题把"体检"本身变成了 bug 源：

* 上游人脸检测器 `none`（视频轴全废）时，`check_env` 照样打「齐了，可以开始」、退出码 0；
* `front_detector` 只要不是 `yunet` 就红的话，将来换实现会被误判；
* 反过来，`degraded` 里有 `front` 却只打 WARN，等于把"画面轴不可信"藏进黄字。

所以把判定收成三条硬规则 + 一条软规则，两个入口都调这里：

| 情况 | 级别 | 退出码 |
|---|---|---|
| `front_detector` 缺失 / `none` / `off` | fail | 非 0 |
| `degraded` 里含 `front`（或旧字段名 `face`） | fail | 非 0 |
| ASCII 临时目录一个都落不下来（`ascii_tmpdir()` 为 None） | fail | 非 0 |
| `front_detector` 是白名单外的**活**检测器（如换实现后的 `haar`） | warn | 0 |
| `degraded` 只含音频/生成轴 | warn | 0 |

`front_detector` 白名单只有 `yunet`：它是唯一被本机标定过 `band {300:0.0, 200:4.3}`
的前端检测器；换成别的名字时我们不知道它的框质量，所以给 warn 而不是悄悄放行。
需要"名字不对也直接红"时设 `DUALGUARD_FRONT_STRICT=1`（比赛机建议开）。
"""

from __future__ import annotations

import os

FRONT_OK = ("yunet",)
FRONT_DEAD = ("", "none", "off", "null", "unavailable", "missing")
# 这些降级项意味着"画面的脸"不可信；其它轴（audio / generated）只影响相应分支
FRONT_DEGRADED_KEYS = ("front", "face")

LEVELS = ("ok", "warn", "fail")


def _norm_degraded(degraded) -> "list[str]":
    if not degraded:
        return []
    if isinstance(degraded, str):
        items = [degraded]
    else:
        try:
            items = list(degraded)
        except TypeError:
            return []
    return [str(x).strip().lower() for x in items if str(x).strip()]


def front_verdict(det, degraded=None, strict: "bool | None" = None) -> "tuple[str, str]":
    """返回 `(level, why)`；level ∈ ok / warn / fail。"""
    if strict is None:
        strict = (os.environ.get("DUALGUARD_FRONT_STRICT") or "").strip() in ("1", "true", "yes")
    d = (det or "").strip().lower() if isinstance(det, str) else ""
    bad = [r for r in _norm_degraded(degraded)
           if any(k in r for k in FRONT_DEGRADED_KEYS)]
    if d in FRONT_DEAD:
        return "fail", "上游人脸检测器不可用（front_detector 为空/none），视频轴等于废掉"
    if bad:
        return "fail", f"检测器是 {d}，但上游自报降级 {','.join(bad)}，画面轴不可信"
    if d in FRONT_OK:
        return "ok", ""
    if strict:
        return "fail", f"检测器 {d} 不在白名单 {'/'.join(FRONT_OK)}（DUALGUARD_FRONT_STRICT=1）"
    return "warn", f"检测器是 {d}，不在白名单 {'/'.join(FRONT_OK)}，但能出框（未标定，仅供参考）"


def ascii_verdict(ascii_dir) -> "tuple[str, str]":
    """ASCII 临时目录判定：拿不到目录就是 fail（YuNet 会静默读不到模型）。"""
    if ascii_dir is None:
        return "fail", ("ASCII 临时目录一个都落不下来：YuNet 会静默读不到模型。"
                        " 先设 DUALGUARD_ASCII_TMP 到纯英文路径，或让启动器建 subst 盘符")
    return "ok", str(ascii_dir)


def overall(*verdicts) -> "tuple[str, list[str]]":
    """把多条 `(level, why)` 合成一条：fail > warn > ok，只收最重那档的原因。"""
    level = "ok"
    for lv, _why in verdicts:
        if lv == "fail":
            level = "fail"
            break
        if lv == "warn":
            level = "warn"
    whys = [why for lv, why in verdicts if lv == level and why]
    return level, whys
