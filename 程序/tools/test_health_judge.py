"""自检判红口径（`shared/health_judge.py`）—— 第七轮三方测试 P1-2/P2-2 的判定标准。

钉住 2号 12-13 14:25 派给 1号 的那个问题：`front_detector≠yunet` 是不是一律算红。
结论是**分情况**：死了（none/空）必红、上游自报 front 降级必红、白名单外的活检测器只黄。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from shared import health_judge as HJ  # noqa: E402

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


def _no_strict():
    old = os.environ.pop("DUALGUARD_FRONT_STRICT", None)
    return old


def _restore(old):
    if old is None:
        os.environ.pop("DUALGUARD_FRONT_STRICT", None)
    else:
        os.environ["DUALGUARD_FRONT_STRICT"] = old


@case("yunet + 无降级 → ok")
def _ok() -> None:
    assert HJ.front_verdict("yunet", []) == ("ok", "")
    assert HJ.front_verdict("Yunet", None) == ("ok", ""), "大小写应当等价"


@case("检测器死掉（空 / none / off / 缺失）→ fail")
def _dead() -> None:
    for det in ("", None, "none", "off", "NULL", 0, "missing"):
        lv, why = HJ.front_verdict(det, [])
        assert lv == "fail", f"det={det!r} 应判 fail，实际 {lv}"
        assert "检测器" in why or "不可用" in why, f"原因文案不对：{why}"


@case("yunet 但上游自报 front 降级 → fail（黄字不能盖住画面轴）")
def _front_degraded() -> None:
    lv, why = HJ.front_verdict("yunet", ["front"])
    assert lv == "fail", f"应当是 fail，实际 {lv}"
    assert "front" in why, f"原因要带降级项：{why}"
    lv2, _ = HJ.front_verdict("yunet", ["face_detector_slow"])
    assert lv2 == "fail", "旧字段名 face* 也要算"


@case("白名单外的活检测器（haar）→ warn，不拦启动")
def _unknown_alive() -> None:
    old = _no_strict()
    try:
        lv, why = HJ.front_verdict("haar", [])
    finally:
        _restore(old)
    assert lv == "warn", f"haar 应当 warn，实际 {lv}"
    assert "haar" in why and "未标定" in why, f"文案要能解释为什么不红：{why}"


@case("DUALGUARD_FRONT_STRICT=1 时白名单外一律 fail")
def _strict() -> None:
    old = _no_strict()
    os.environ["DUALGUARD_FRONT_STRICT"] = "1"
    try:
        lv, why = HJ.front_verdict("haar", [])
        lv_direct, _ = HJ.front_verdict("haar", [], strict=True)
        lv_off, _ = HJ.front_verdict("haar", [], strict=False)
    finally:
        _restore(old)
    assert lv == "fail" and lv_direct == "fail", f"严格模式应 fail：{lv}/{lv_direct}"
    assert "STRICT" in why, f"原因要写清是严格模式：{why}"
    assert lv_off == "warn", "显式 strict=False 时应当覆环境变量"


@case("非 front 的降级只 warn（音频/生成轴不影响画面判定）")
def _other_degraded() -> None:
    lv, why = HJ.front_verdict("yunet", ["audio_recheck"])
    assert lv == "ok", f"音频降级不该拦住画面轴：{lv} {why}"
    lv2, why2 = HJ.front_verdict("haar", ["generated"])
    assert lv2 == "warn", f"应为 warn：{lv2}"
    assert "generated" not in why2, "非 front 的降级不该出现在 front 原因里"


@case("ASCII 目录拿不到 → fail 且给出可操作的两条路")
def _ascii() -> None:
    lv, why = HJ.ascii_verdict(None)
    assert lv == "fail", f"应为 fail：{lv}"
    assert "DUALGUARD_ASCII_TMP" in why and "subst" in why, f"要给两条修法：{why}"
    lv2, why2 = HJ.ascii_verdict("C:\\Temp")
    assert lv2 == "ok" and why2 == "C:\\Temp", f"正常目录应原样返回：{lv2} {why2}"


@case("overall 合成：fail 压过 warn，原因全收")
def _overall() -> None:
    lv, whys = HJ.overall(("ok", ""), ("warn", "w1"), ("fail", "f1"), ("warn", "w2"))
    assert lv == "fail", f"应合成 fail：{lv}"
    assert "f1" in whys, f"fail 原因丢了：{whys}"
    assert "w1" not in whys, "fail 时不该再列 warn 原因"
    lv2, whys2 = HJ.overall(("ok", ""), ("warn", "w1"))
    assert lv2 == "warn" and whys2 == ["w1"], f"只有 warn 时：{lv2} {whys2}"
    lv3, whys3 = HJ.overall()
    assert lv3 == "ok" and whys3 == [], "空输入应 ok"


def main() -> int:
    print(f"\n合计 {PASSED + len(FAILED)} 项：{PASSED} 通过 / {len(FAILED)} 失败")
    for f in FAILED:
        print("  -", f)
    return 0 if not FAILED else 1


if __name__ == "__main__":
    sys.exit(main())
