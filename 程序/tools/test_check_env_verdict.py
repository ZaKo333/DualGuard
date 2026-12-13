"""`check_env.py` 的判红接线 —— 第七轮 P1-2：体检说"齐了"但视频轴其实全废。

`shared/health_judge.py` 只给口径，真正让 `01-环境自检.bat` 退出码变非 0 的，
是 `check_env.py` 把 `front_verdict` / `ascii_verdict` 的 `fail` 落成 `FAIL` 行。
这组用例把那条线钉住：三条必红、一条只黄、没起服务不算红。

打桩方式：`_get_json` 换成假 healthz（不真起服务），`shared.ascii_tmp.ascii_tmpdir`
换成返回 None（模拟现场"六个候选全不可写"）。
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]          # 程序/
REPO = HERE.parent                                  # 仓库根
sys.path.insert(0, str(HERE))

_spec = importlib.util.spec_from_file_location("check_env_mod", REPO / "check_env.py")
CE = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(CE)

FAILED: list[str] = []
PASSED = 0


def case(name):
    def deco(fn):
        global PASSED
        try:
            fn()
        except AssertionError as exc:
            FAILED.append(f"{name}：{exc}")
            print(f"[FAIL] {name}：{exc}")
        except Exception as exc:                      # noqa: BLE001
            FAILED.append(f"{name}：{type(exc).__name__} {exc}")
            print(f"[FAIL] {name}：{type(exc).__name__} {exc}")
        else:
            PASSED += 1
            print(f"[ok] {name}")
        return fn
    return deco


def _reset() -> None:
    CE.RESULTS.clear()


def _levels() -> "list[str]":
    return [r["level"] for r in CE.RESULTS]


def _detail(item: str) -> str:
    for r in CE.RESULTS:
        if r["item"] == item:
            return r["detail"]
    return ""


def _healthz(info: dict) -> None:
    CE._get_json = lambda url, timeout=1.5: info       # noqa: ARG005


def _healthz_boom() -> None:
    def boom(url, timeout=1.5):                        # noqa: ARG001
        raise OSError("connection refused")
    CE._get_json = boom


def _no_strict() -> None:
    old = os.environ.pop("DUALGUARD_FRONT_STRICT", None)
    return old


def _restore_strict(old) -> None:
    if old is None:
        os.environ.pop("DUALGUARD_FRONT_STRICT", None)
    else:
        os.environ["DUALGUARD_FRONT_STRICT"] = old


@case("detector=none → FAIL（不再是 WARN）")
def _front_dead() -> None:
    _reset()
    _healthz({"front_detector": "none", "degraded": []})
    CE.check_front()
    assert "FAIL" in _levels(), f"应当是 FAIL：{_levels()}"
    assert "yanet" not in _detail("上游人脸检测器"), "不该出现别的字段"


@case("detector=yunet 但 degraded 含 front → FAIL")
def _front_degraded() -> None:
    _reset()
    _healthz({"front_detector": "yunet", "degraded": ["front"]})
    CE.check_front()
    assert "FAIL" in _levels(), f"上游自报画面轴降级必须红：{_levels()}"


@case("detector=yunet、degraded 空 → OK")
def _front_ok() -> None:
    _reset()
    _healthz({"front_detector": "yunet", "degraded": []})
    CE.check_front()
    assert _levels() == ["OK"], f"应当是 OK：{_levels()}"


@case("degraded 只有 audio → OK（不拦视频轴）")
def _front_audio_degraded() -> None:
    _reset()
    _healthz({"front_detector": "yunet", "degraded": ["audio"]})
    CE.check_front()
    assert _levels() == ["OK"], f"音频降级不该拦画面轴：{_levels()}"


@case("白名单外的活检测器（haar）→ 只 WARN，退出码仍是 0")
def _front_foreign() -> None:
    old = _no_strict()
    try:
        _reset()
        _healthz({"front_detector": "haar", "degraded": []})
        CE.check_front()
    finally:
        _restore_strict(old)
    assert _levels() == ["WARN"], f"应当是 WARN：{_levels()}"
    assert "FAIL" not in _levels(), "换实现不该直接判红"


@case("DUALGUARD_FRONT_STRICT=1 时白名单外升 FAIL（比赛机）")
def _front_strict() -> None:
    old = os.environ.get("DUALGUARD_FRONT_STRICT")
    os.environ["DUALGUARD_FRONT_STRICT"] = "1"
    try:
        _reset()
        _healthz({"front_detector": "haar", "degraded": []})
        CE.check_front()
    finally:
        _restore_strict(old)
    assert _levels() == ["FAIL"], f"严格模式应当红：{_levels()}"


@case("服务没起 → INFO 跳过（离线自检不该全红）")
def _front_offline() -> None:
    _reset()
    _healthz_boom()
    CE.check_front()
    assert _levels() == ["INFO"], f"连不上应当是 INFO：{_levels()}"
    assert "跳过" in _detail("上游人脸检测器"), f"详情要写清跳过：{_detail('上游人脸检测器')}"


@case("老服务端没有 front_detector 字段 → INFO 跳过")
def _front_no_key() -> None:
    _reset()
    _healthz({"ok": True, "degraded": []})
    CE.check_front()
    assert _levels() == ["INFO"], f"缺字段应当跳过：{_levels()}"


@case("ASCII 目录一个都落不下来 → FAIL")
def _ascii_fail() -> None:
    from shared import ascii_tmp as AT
    old = AT.ascii_tmpdir
    AT.ascii_tmpdir = lambda: None
    try:
        _reset()
        CE.check_ascii_tmp()
    finally:
        AT.ascii_tmpdir = old
    assert _levels() == ["FAIL"], f"应当是 FAIL：{_levels()}"
    assert "静默" in _detail("ASCII 临时目录"), f"要说清后果：{_detail('ASCII 临时目录')}"


@case("ASCII 目录可用 → OK 并打印路径")
def _ascii_ok() -> None:
    from shared import ascii_tmp as AT
    old = AT.ascii_tmpdir
    AT.ascii_tmpdir = lambda: Path(os.environ.get("TEMP") or "C:\\Windows\\Temp")
    try:
        _reset()
        CE.check_ascii_tmp()
    finally:
        AT.ascii_tmpdir = old
    assert _levels() == ["OK"], f"应当是 OK：{_levels()}"


@case("main() 有 FAIL 时返回 1、只有 WARN 时返回 0")
def _exit_codes() -> None:
    import contextlib
    import io

    calls = [name for name in dir(CE) if name.startswith("check_")]
    old = {name: getattr(CE, name) for name in calls}
    saved_argv = sys.argv
    try:
        for name in calls:
            setattr(CE, name, lambda: None)
        sys.argv = ["check_env.py"]
        _reset()
        CE.add("FAIL", "假致命项", "x", "")
        with contextlib.redirect_stdout(io.StringIO()):
            rc_fail = CE.main()

        _reset()
        CE.add("WARN", "假警告项", "x", "")
        with contextlib.redirect_stdout(io.StringIO()):
            rc_warn = CE.main()
    finally:
        for name, fn in old.items():
            setattr(CE, name, fn)
        sys.argv = saved_argv
    assert rc_fail == 1, f"有 FAIL 必须返回 1，实际 {rc_fail}"
    assert rc_warn == 0, f"只有 WARN 应当返回 0，实际 {rc_warn}"


def main() -> int:
    print(f"\n合计 {PASSED + len(FAILED)} 项：{PASSED} 通过 / {len(FAILED)} 失败")
    for f in FAILED:
        print("  -", f)
    return 0 if not FAILED else 1


if __name__ == "__main__":
    sys.exit(main())
