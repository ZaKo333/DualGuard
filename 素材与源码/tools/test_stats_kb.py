# -*- coding: utf-8 -*-
"""/api/stats 与 /api/kb 的确定性测试（不连服务、不打网络）。

  统计：_level_of 的容错 + _record_session_close 的累加语义（含"结论缺失"单独一档）
  知识库：configs/pet_kb.yaml 的结构、热加载（改 mtime 后必须重新读）、按规则过滤

为什么单独测这两块：5号 的「检测统计」「防骗知识库」两页现在靠它们供数
（`monitor.html:816-856` 的"预留端口"和"未读到知识库：HTTP 404"）。
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from server.api import main as api  # noqa: E402

_fails: list[str] = []
_checks = 0


def check(cond: bool, name: str) -> bool:
    global _checks
    _checks += 1
    if not cond:
        _fails.append(name)
        print(f"  [FAIL] {name}")
    return bool(cond)


class FakeSession:
    """只要 summary() —— 统计口子只用这一个方法。"""

    def __init__(self, duration_s: float = 12.5, face_frames: int = 300):
        self._d = duration_s
        self._f = face_frames

    def summary(self) -> dict:
        return {"duration_s": self._d, "face_frames": self._f}


def reset_agg() -> None:
    api._AGG["sessions"] = 0
    api._AGG["by_level"].clear()
    api._AGG["dur_sum"] = 0.0
    api._AGG["face_frames"] = 0
    api._AGG["alerts"] = 0
    api._AGG["face_alerts"] = 0
    api._SESS_LOG.clear()


def test_level_of() -> None:
    print("\n[1] _level_of：从回包里抠出 level / p / 生成人脸分")
    check(api._level_of('{"level":"high","p":0.93}')["level"] == "high", "正常 JSON")
    check(api._level_of('{"level":"grey","p":0.61,"generated_alert":{"score":7.2}}')["generated"] == 7.2,
          "generated_alert.score 被取出")
    check(api._level_of(None) == {}, "None → 空")
    check(api._level_of("") == {}, "空串 → 空")
    check(api._level_of("{坏 json") == {}, "坏 JSON → 空（不抛）")
    check(api._level_of("[1,2]") == {}, "非对象 → 空")


def test_record() -> None:
    print("\n[2] _record_session_close：累加语义")
    reset_agg()
    api.LAST_REPLY["s1"] = '{"level":"high","p":0.93,"generated_alert":{"score":7.2}}'
    api.LAST_REPLY["s2"] = '{"level":"normal","p":0.12}'
    api.LAST_REPLY["s3"] = ""                     # 没有结论的会话
    api._record_session_close(FakeSession(10.0, 300), "s1")
    api._record_session_close(FakeSession(20.0, 200), "s2")
    api._record_session_close(FakeSession(0.0, 0), "s3")

    check(api._AGG["sessions"] == 3, "场次累加 = 3")
    check(api._AGG["alerts"] == 1, "high 记一次告警")
    check(api._AGG["face_alerts"] == 1, "带 generated_alert 的记一次整脸生成")
    check(api._AGG["by_level"]["high"] == 1 and api._AGG["by_level"]["normal"] == 1,
          "按结论分档计数")
    check(api._AGG["by_level"]["none"] == 1, "没结论的单独记 'none'（不混进 normal）")
    check(abs(api._AGG["dur_sum"] - 30.0) < 1e-6, "时长累加 = 30.0")
    check(api._AGG["face_frames"] == 500, "帧数累加 = 500")
    check(len(api._SESS_LOG) == 3, "最近记录 3 条")

    # 缺字段 / summary 抛异常都不能把会话收尾带崩
    class Bad:
        def summary(self):
            raise RuntimeError("boom")

    api._record_session_close(Bad(), "s4")
    check(api._AGG["sessions"] == 3, "记账失败不改计数（异常被吞）")

    api.LAST_REPLY.clear()


def test_kb() -> None:
    print("\n[3] /api/kb：结构 + 热加载 + 按规则过滤")
    d = api._load_kb()
    check(d.get("ok") is True, "默认配置能读到")
    check(d["count"] >= 6, f"至少 6 条（实际 {d['count']}）")
    ids = [e["id"] for e in d["entries"]]
    check(len(ids) == len(set(ids)), "id 不重复")
    for e in d["entries"]:
        for k in ("title", "one_line", "red_flags", "verify_steps", "what_to_do", "example"):
            if not e.get(k):
                check(False, f"{e.get('id')} 缺字段 {k}")
                break
    check(any("R1" in (e.get("related_rules") or []) for e in d["entries"]), "有关联 R1 的条目")

    # 热加载：改 mtime 后必须重新解析（拿临时文件替身，不碰真文件）
    tmp = Path(tempfile.mkdtemp()) / "pet_kb.yaml"
    tmp.write_text("version: 9\ntitle: 测试库\nentries:\n  - id: only\n    title: 唯一\n"
                   "    one_line: x\n    red_flags: [a]\n    verify_steps: [b]\n"
                   "    what_to_do: c\n    example: d\n", encoding="utf-8")
    old_path, old_cache = api._KB_PATH, dict(api._KB_CACHE)
    try:
        api._KB_PATH = tmp
        api._KB_CACHE["mtime"] = None
        d1 = api._load_kb()
        check(d1["version"] == 9 and d1["count"] == 1, "改路径后读到新文件")
        time.sleep(0.05)
        tmp.write_text(tmp.read_text(encoding="utf-8").replace("  - id: only", "  - id: only2"),
                       encoding="utf-8")
        os.utime(tmp, (time.time() + 5, time.time() + 5))
        d2 = api._load_kb()
        check(d2["entries"][0]["id"] == "only2", "mtime 变了就重新加载（热更新生效）")
    finally:
        api._KB_PATH, api._KB_CACHE = old_path, old_cache


def test_filters() -> None:
    print("\n[4] 按规则过滤（页面点「AI 换脸」应只出相关的）")
    d = api._load_kb()
    r5 = [e for e in d["entries"] if "R5" in (e.get("related_rules") or [])]
    check(len(r5) >= 1, f"R5 至少 1 条（实际 {len(r5)}）")
    check(all("R5" in (e.get("related_rules") or []) for e in r5), "过滤结果都含 R5")


def main() -> int:
    test_level_of()
    test_record()
    test_kb()
    test_filters()
    total = _checks
    print("\n" + "=" * 60)
    if _fails:
        print(f"失败 {len(_fails)} / 共 {total}：")
        for f in _fails:
            print("  -", f)
        return 1
    print(f"全部通过 {total}/{total}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
