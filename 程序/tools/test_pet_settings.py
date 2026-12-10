# -*- coding: utf-8 -*-
"""桌宠设置对象（server/core/pet_settings.py）的确定性测试。

覆盖 47 号文档里"定死"的几条：
    · 默认值与取值域（三档球径、三档 level_filter、dbfs 夹取）
    · 文件不存在 → 回默认值**并落盘**
    · 坏文件 → 备份 .bad + 回默认值（不能让服务起不来）
    · PUT 校验：非法值回错、dbfs 越界夹取（47 §三 明确要求夹而不是报错）

全部在临时目录里跑，不污染真机 %LOCALAPPDATA%。
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from server.core import pet_settings as ps  # noqa: E402

_fails: list[str] = []
_checks = 0


def check(cond: bool, name: str) -> bool:
    global _checks
    _checks += 1
    if not cond:
        _fails.append(name)
        print(f"  [FAIL] {name}")
    return bool(cond)


class Tmp:
    def __enter__(self):
        self.dir = Path(tempfile.mkdtemp())
        self._old = ps.app_dir
        ps.app_dir = lambda: self.dir
        return self

    def __exit__(self, *exc):
        ps.app_dir = self._old
        return False


def test_defaults() -> None:
    print("\n[1] 默认值")
    d = ps.normalize(None)
    check(d["listen_enabled"] is True, "listen_enabled 默认 True")
    check(d["min_speech_dbfs"] == 0.35, "dbfs 默认 0.35")
    check(d["level_filter"] == "warn_danger", "level_filter 默认 warn_danger")
    check(d["ball_scale"] == 0.875, "ball_scale 默认 0.875")
    check(ps.BALL_PX[0.875] == 56, "0.875 → 56px")
    check(ps.BALL_PX[0.75] == 48 and ps.BALL_PX[1.0] == 64, "另两档 48/64")


def test_normalize() -> None:
    print("\n[2] normalize：补齐而不是整份丢弃")
    d = ps.normalize({"min_speech_dbfs": 9.9, "ball_scale": 0.5,
                      "level_filter": "whatever", "unknown": 1})
    check(d["min_speech_dbfs"] == 0.80, "dbfs 超上限夹到 0.80")
    check(d["ball_scale"] == 0.875, "非法球径回默认")
    check(d["level_filter"] == "warn_danger", "非法过滤档回默认")
    check("unknown" not in d, "多余字段被丢掉")
    check(ps.normalize({"min_speech_dbfs": -5})["min_speech_dbfs"] == 0.20, "dbfs 超下限夹到 0.20")
    check(ps.normalize({"min_speech_dbfs": "0.457"})["min_speech_dbfs"] == 0.46, "两位小数")


def test_validate() -> None:
    print("\n[3] validate_strict：非法值要给错，dbfs 例外（夹取）")
    obj, err = ps.validate_strict({"version": 1, "ball_scale": 0.9})
    check(err is not None and "ball_scale" in err, "非法球径 → 报错")
    obj, err = ps.validate_strict({"version": 1, "level_filter": "all"})
    check(err is None and obj["level_filter"] == "all", "合法 level_filter 通过")
    obj, err = ps.validate_strict({"version": 1, "level_filter": "loud"})
    check(err is not None, "非法 level_filter → 报错")
    obj, err = ps.validate_strict({"version": 1, "min_speech_dbfs": 5})
    check(err is None and obj["min_speech_dbfs"] == 0.80, "dbfs 越界不报错，夹到 0.80")
    obj, err = ps.validate_strict("not a dict")  # type: ignore[arg-type]
    check(err is not None, "非对象 → 报错")


def test_io() -> None:
    print("\n[4] 落盘 / 读回 / 坏文件")
    with Tmp() as t:
        p = t.dir / "pet_settings.json"
        check(not p.exists(), "起点没有文件")
        d = ps.load()
        check(p.exists(), "文件不存在时 load() 顺手落盘")
        check(d["ball_scale"] == 0.875, "落盘的是默认值")

        d["listen_enabled"] = False
        d["ball_scale"] = 1.0
        ps.save(d)
        back = ps.load()
        check(back["listen_enabled"] is False and back["ball_scale"] == 1.0, "改完读回一致")
        check(not (t.dir / "pet_settings.tmp").exists(), "原子写不残留 .tmp")

        p.write_text("{ 这不是 json", encoding="utf-8")
        d2 = ps.load()
        check(d2["ball_scale"] == 0.875, "坏文件回默认值")
        check((t.dir / "pet_settings.bad").exists(), "坏文件被备份成 .bad")


def test_is_silent() -> None:
    """level_filter → 播不播（2号 13:25：这是"播报"开关，不是判定开关）。

    桌宠（tools/mic_cue.py）按这个给事件打 `silent`，事件本身照样进 /ws/pet 与 history。
    """
    print("\n[5] level_filter → silent")
    check(ps.is_silent("info", "all") is False, "all：info 也播")
    check(ps.is_silent("danger", "all") is False, "all：danger 播")

    check(ps.is_silent("info", "warn_danger") is True, "warn_danger：info 不播（留痕）")
    check(ps.is_silent("warn", "warn_danger") is False, "warn_danger：warn 播")
    check(ps.is_silent("danger", "warn_danger") is False, "warn_danger：danger 播")

    check(ps.is_silent("info", "danger_only") is True, "danger_only：info 不播")
    check(ps.is_silent("warn", "danger_only") is True, "danger_only：warn 也不播")
    check(ps.is_silent("danger", "danger_only") is False, "danger_only：danger 播")

    # 脏输入：级别大小写/空白、非法 filter 退回 all（宁可多播，不要静默吞掉告警）
    check(ps.is_silent("DANGER", "warn_danger") is False, "大小写归一：DANGER 播")
    check(ps.is_silent(" warn ", "danger_only") is True, "空白归一：warn 在 danger_only 下不播")
    check(ps.is_silent("", "warn_danger") is True, "空级别按 info 处理：不播")
    check(ps.is_silent("warn", "乱写") is False, "非法 filter 退回 all：warn 播")


def main() -> int:
    test_defaults()
    test_normalize()
    test_validate()
    test_io()
    test_is_silent()
    print("\n" + "=" * 60)
    if _fails:
        print(f"失败 {len(_fails)} / 共 {_checks}：")
        for f in _fails:
            print("  -", f)
        return 1
    print(f"全部通过 {_checks}/{_checks}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
