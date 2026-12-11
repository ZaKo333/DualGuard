"""回环打不开时的兜底自测（2号 2026-12-11 14:22 派给 1号的第 2 条）。

背景：桌宠默认源已改成 `loopback`（`launch_all.py`）。演示机只有耳机、或回环设备
被会议软件独占时，`--source loopback` 原来在 `resolve_source()` 里直接抛，进程起不来，
现场没法救。现在的约定是：**打一行 WARN 后退回 auto**（auto 会再试回环，失败才落麦克风），
既不静默换源，也不直接退出。

这里用假的 `_pick_loopback` / `_pick_mic` 把三条路径钉住：
显式 loopback 打不开 → 落到麦克风且日志有 WARN；显式 loopback 能用 → 仍走回环；
显式 mic → 不碰回环。

用法：`python tools\\test_loopback_fallback.py`
"""
from __future__ import annotations

import contextlib
import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server.core import mic_vad  # noqa: E402

_fail = 0
_pass = 0


def check(cond: bool, name: str, extra: str = "") -> None:
    global _fail, _pass
    if cond:
        _pass += 1
        print(f"  [OK] {name}")
    else:
        _fail += 1
        print(f"  [XX] {name}{('  ' + extra) if extra else ''}")


class _Dev:
    """soundcard 设备的替身：只用到 `.name`。"""

    def __init__(self, name: str) -> None:
        self.name = name


def _resolve(source: str, *, loopback_down: bool, mic_down: bool = False) -> tuple[str, str, str]:
    """跑一次 resolve_source，返回 (设备名, 标签, 输出)。不改全局状态太久。"""
    old_lb, old_mic = mic_vad._pick_loopback, mic_vad._pick_mic

    def fake_lb(device=None):
        if loopback_down:
            raise RuntimeError("没有回环设备")
        return _Dev("假回环")

    def fake_mic(device=None):
        if mic_down:
            raise RuntimeError("系统里没有可用的录音设备")
        return _Dev("假麦克风")

    mic_vad._pick_loopback, mic_vad._pick_mic = fake_lb, fake_mic
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            dev, label = mic_vad.resolve_source(mic_vad.MicConfig(source=source))
        return dev.name, label, buf.getvalue()
    finally:
        mic_vad._pick_loopback, mic_vad._pick_mic = old_lb, old_mic


def main() -> int:
    print("== 显式 loopback，回环打不开 ==")
    try:
        name, label, out = _resolve("loopback", loopback_down=True)
        check(name == "假麦克风", "退回麦克风（没抛异常）", name)
        check(label == "麦克风", "标签是「麦克风」，界面上看得出来", label)
        check("[WARN]" in out and "回环不可用" in out, "日志里有一行 WARN", out.strip()[:80])
        check("回环" not in out.split("[WARN]")[0], "WARN 之前没有假装成功")
    except Exception as exc:  # noqa: BLE001
        check(False, "显式 loopback 打不开时应兜底而不是抛", f"{type(exc).__name__}: {exc}")

    print("== 显式 loopback，回环可用 ==")
    name, label, out = _resolve("loopback", loopback_down=False)
    check(name == "假回环", "仍走回环（兜底没有抢走正常路径）", name)
    check(label == "回环", "标签是「回环」", label)
    check("[WARN]" not in out, "没有多余的 WARN", out.strip()[:80])

    print("== 显式 mic ==")
    name, label, out = _resolve("mic", loopback_down=True)
    check(name == "假麦克风", "mic 直接拿麦克风，不试回环", name)
    check(label == "麦克风", "标签是「麦克风」", label)

    print("== auto，回环可用 / 不可用 ==")
    n1, l1, _ = _resolve("auto", loopback_down=False)
    n2, l2, o2 = _resolve("auto", loopback_down=True)
    check((n1, l1) == ("假回环", "回环"), "auto 优先回环", f"{n1}/{l1}")
    check((n2, l2) == ("假麦克风", "麦克风"), "auto 回退麦克风", f"{n2}/{l2}")
    check("回环不可用" in o2, "auto 的回退也留了日志", o2.strip()[:80])

    print("== 两条都不可用 ==")
    try:
        _resolve("loopback", loopback_down=True, mic_down=True)
        check(False, "两条都没有时应抛错（不能静默返回空设备）")
    except Exception as exc:  # noqa: BLE001
        check("没有可用的录音设备" in str(exc), "两条都没有时抛 RuntimeError 且原因清楚", str(exc))

    print(f"\n结果：{_pass} 通过 / {_fail} 失败")
    return 0 if _fail == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
