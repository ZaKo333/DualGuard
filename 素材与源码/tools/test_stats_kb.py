# -*- coding: utf-8 -*-
"""/api/stats 与 /api/kb 的确定性测试（不连服务、不打网络）。

  统计：_level_of 容错 + 账本读写（跨"重启"）+ range/汇总/按天聚合
  知识库：data/kb.json 结构、tags 命中排序、文件缺失时返回空列表而不是 500

字段形状按 2号 2026-12-08 16:20 定的来（totals / first_alarm_ms / by_day / by_level）。
"""

from __future__ import annotations

import json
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
    def __init__(self, duration_s: float = 12.5, face_frames: int = 300):
        self._d = duration_s
        self._f = face_frames

    def summary(self) -> dict:
        return {"duration_s": self._d, "face_frames": self._f}


class TmpLedger:
    """把账本指到临时目录，别污染真机的 %LOCALAPPDATA%。"""

    def __enter__(self):
        self._old = api._ledger_path
        self.dir = Path(tempfile.mkdtemp())
        api._ledger_path = lambda: self.dir / "stats_ledger.jsonl"
        return self

    def __exit__(self, *exc):
        api._ledger_path = self._old
        return False


def test_level_of() -> None:
    print("\n[1] _level_of：从回包里抠 level / p / 生成人脸分")
    check(api._level_of('{"level":"high","p":0.93}')["level"] == "high", "正常 JSON")
    check(api._level_of('{"level":"grey","p":0.61,"generated_alert":{"score":7.2}}')["generated"] == 7.2,
          "generated_alert.score 被取出")
    for bad in (None, "", "{坏 json", "[1,2]"):
        check(api._level_of(bad) == {}, f"{bad!r} → 空（不抛）")


def test_ledger() -> None:
    print("\n[2] 账本：写一行为一记，按天聚合，跨重启仍在")
    with TmpLedger() as t:
        for i, (lvl, gen) in enumerate([("high", 7.2), ("normal", None), (None, None)]):
            api.LAST_REPLY[f"s{i}"] = json.dumps({"level": lvl, "p": 0.9 if lvl else None,
                                                  **({"generated_alert": {"score": gen}} if gen else {})})
            api._record_session_close(FakeSession(10.0 * (i + 1), 100 * (i + 1)), f"s{i}")
        api.LAST_REPLY.clear()

        lines = (t.dir / "stats_ledger.jsonl").read_text(encoding="utf-8").strip().splitlines()
        check(len(lines) == 3, f"账本写了 3 行（实际 {len(lines)}）")
        recs = [json.loads(x) for x in lines]
        check(recs[0]["level"] == "high" and recs[0]["generated"] == 7.2, "第一行带 high + 生成分")
        check(recs[2]["level"] is None, "没结论的记 None（不冒充 normal）")
        check(all("first_alarm_ms" in r for r in recs), "每行都有 first_alarm_ms 字段（当前为 null）")

        got = api._ledger_read(7)
        check(len(got) == 3, "7 天内读回 3 条")
        check(api._ledger_read(0) == [] or len(api._ledger_read(0)) == 3, "0 天窗口不炸")

        # summary 抛异常不能带崩收尾
        class Bad:
            def summary(self):
                raise RuntimeError("boom")

        api._record_session_close(Bad(), "bad")
        check(len((t.dir / "stats_ledger.jsonl").read_text(encoding="utf-8").strip().splitlines()) == 3,
              "记账异常不新增行")


def test_stats_shape() -> None:
    print("\n[3] /api/stats：字段形状 + 汇总口径")
    import asyncio

    with TmpLedger() as t:
        now = time.time()
        rows = [
            {"ts": now, "level": "high", "generated": 7.1, "duration_s": 10.0, "first_alarm_ms": 8000},
            {"ts": now, "level": "high", "generated": None, "duration_s": 20.0, "first_alarm_ms": 12000},
            {"ts": now, "level": "grey", "generated": None, "duration_s": 30.0, "first_alarm_ms": None},
            {"ts": now, "level": "normal", "generated": None, "duration_s": 40.0, "first_alarm_ms": None},
        ]
        (t.dir / "stats_ledger.jsonl").write_text(
            "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

        s = asyncio.run(api.stats(range="week"))
        check(s["range"] == "week", "range 回显")
        check(s["totals"]["sessions"] == 4, "sessions=4")
        check(s["totals"]["ai_hits"] == 2, "ai_hits=2（high 两场）")
        check(abs(s["totals"]["hit_rate"] - 0.5) < 1e-9, "hit_rate=0.5")
        check(s["by_level"] == {"high": 2, "grey": 1, "low": 1}, "by_level 三档")
        check(len(s["by_day"]) == 1, "by_day 今天一条")
        check(s["by_day"][0]["sessions"] == 4 and s["by_day"][0]["ai_hits"] == 2, "by_day 计数")
        check(s["first_alarm_ms"]["samples"] == 2, "first_alarm_ms 只统计有打点的（2 条）")
        check(s["first_alarm_ms"]["p50"] == 8000.0, "p50=8000")
        check(asyncio.run(api.stats(range="month"))["range"] == "month", "range=month 生效")

        # 2026-12-09 14:15：level 为空的行不算会话（2号 口径：只算至少判定过一次的）
        rows.append({"ts": now, "level": None, "generated": None,
                     "duration_s": 3.0, "first_alarm_ms": None})
        (t.dir / "stats_ledger.jsonl").write_text(
            "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
        s2 = asyncio.run(api.stats(range="week"))
        check(s2["totals"]["sessions"] == 4, f"未判定会话不进分母（仍 4，实际 {s2['totals']['sessions']}）")
        check(abs(s2["totals"]["hit_rate"] - 0.5) < 1e-9, "命中率不被空会话稀释")
        check(s2["by_day"][0]["sessions"] == 4, "by_day 同样只算判定过的")
        check(sum(s2["by_level"].values()) == 4, "by_level 合计仍 4")

    print("\n[3b] 画质分级：退化占比（5号 要的「平均退化帧占比」KPI）")
    # 两场有画质、一场老行没有 → 平均只对**有值**的求，老行按缺失处理不当 0
    with TmpLedger() as t:
        now = time.time()
        rows = [
            {"ts": now, "level": "grey", "grades": {"0": 10, "1": 6, "2": 4},
             "face_frames": 20, "degraded_ratio": 0.5, "heavy_ratio": 0.2, "mild_ratio": 0.3},
            {"ts": now, "level": "normal", "grades": {"0": 30, "1": 0, "2": 0},
             "face_frames": 30, "degraded_ratio": 0.0, "heavy_ratio": 0.0, "mild_ratio": 0.0},
            {"ts": now, "level": "high", "face_frames": 5},
            {"ts": now, "level": None, "grades": {"0": 1, "1": 1, "2": 0},
             "face_frames": 2, "degraded_ratio": 0.5, "heavy_ratio": 0.0, "mild_ratio": 0.5},
        ]
        (t.dir / "stats_ledger.jsonl").write_text(
            "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
        s3 = asyncio.run(api.stats(range="week"))
        check(abs(s3["totals"]["degraded_ratio"] - 0.25) < 1e-9,
              f"平均退化占比=(0.5+0.0)/2=0.25（实际 {s3['totals']['degraded_ratio']}）")
        check(abs(s3["totals"]["heavy_ratio"] - 0.1) < 1e-9,
              f"平均重糊占比=(0.2+0.0+0.0)/3=0.1（实际 {s3['totals']['heavy_ratio']}）")
        # 轻退化（1 档）平均：只对有值的场次平均，老行（没有 mild_ratio）跳过 → (0.3+0.0)/2 = 0.15
        check(abs(s3["totals"]["mild_ratio"] - 0.15) < 1e-9,
              f"平均轻糊占比=(0.3+0.0)/2=0.15（实际 {s3['totals']['mild_ratio']}）")
        check(s3["totals"]["face_frames"] == 55, f"总帧数只算判定过的（20+30+5=55，实际 {s3['totals']['face_frames']}）")
        check(s3["totals"]["sessions"] == 3, "未判定那场不进分母（含画质也不算）")

    # 会话里没有帧 → degraded_ratio None（页面显示「—」，不是 0）
    check(api._degraded_ratio({"grades": {"0": 0, "1": 0, "2": 0}}) is None, "零帧 → None")
    check(api._degraded_ratio({}) is None, "没有 grades → None")
    check(abs(api._degraded_ratio({"grades": {1: 3, 2: 1}}) - 1.0) < 1e-9, "整型键也认，1/2 档算退化")
    check(api._grades_of({"grades": {"0": 2, "1": 3}}) == {"0": 2, "1": 3, "2": 0}, "缺档补 0")

    # 2 档单拎（1 档在本链路是常态基线，degraded_ratio 恒≈1 没分辨力）
    check(abs(api._heavy_ratio({"grades": {"0": 10, "1": 6, "2": 4}}) - 0.2) < 1e-9, "重糊占比 4/20=0.2")
    check(abs(api._mild_ratio({"grades": {"0": 10, "1": 6, "2": 4}}) - 0.3) < 1e-9, "轻糊占比 6/20=0.3")
    check(api._heavy_ratio({"grades": {"0": 0, "1": 0, "2": 0}}) is None, "重糊：零帧 → None")
    check(api._mild_ratio({}) is None, "轻糊：没有 grades → None")
    check(abs(api._degraded_ratio({"grades": {"0": 0, "1": 90, "2": 10}}) - 1.0) < 1e-9,
          "1 档占满时 degraded_ratio=1.0（这就是它没分辨力的证据）")
    check(abs(api._heavy_ratio({"grades": {"0": 0, "1": 90, "2": 10}}) - 0.1) < 1e-9,
          "同一批帧重糊占比只有 0.1（有分辨力）")

    # /api/stats/sessions 透传
    with TmpLedger() as t:
        now = time.time()
        (t.dir / "stats_ledger.jsonl").write_text(json.dumps(
            {"ts": now, "sid": "x", "level": "grey", "grades": {"0": 1, "1": 1, "2": 2},
             "degraded_ratio": 0.75, "heavy_ratio": 0.5, "mild_ratio": 0.25}) + "\n", encoding="utf-8")
        got = asyncio.run(api.stats_sessions(limit=5))
        it = got["items"][0]
        check(it["degraded_ratio"] == 0.75, "sessions 行带退化占比")
        check(it["heavy_ratio"] == 0.5, "sessions 行带重糊占比")
        check(it["mild_ratio"] == 0.25, "sessions 行带轻糊占比")
        check(it["grades"] == {"0": 1, "1": 1, "2": 2}, "sessions 行带三档计数")
        check("first_frame_high_ms" not in it, "仍然不泄露帧级首警")

        empty = asyncio.run(api.stats(range="week")) if False else None
    # 空账本
    with TmpLedger():
        s0 = asyncio.run(api.stats(range="week"))
        check(s0["totals"]["sessions"] == 0 and s0["totals"]["hit_rate"] is None, "空账本 hit_rate=None")
        check(s0["by_day"] == [] and s0["first_alarm_ms"]["samples"] == 0, "空账本 by_day/样本为 0")


def test_kb() -> None:
    print("\n[4] /api/kb：结构 + tags 命中排序 + 缺文件时空列表")
    import asyncio

    d = api._load_kb()
    items = d.get("items") or []
    check(len(items) >= 6, f"至少 6 条（实际 {len(items)}）")
    ids = [i["id"] for i in items]
    check(len(ids) == len(set(ids)), "id 不重复")
    for it in items:
        for k in ("id", "title", "tags", "body"):
            if not it.get(k):
                check(False, f"{it.get('id')} 缺字段 {k}")
                break
    check(all(isinstance(i["tags"], list) for i in items), "tags 都是数组")

    r = asyncio.run(api.kb(tags="ai_face,voice_clone,transfer"))
    check(len(r["items"]) == 3, "带 tags 时最多返回 3 条")
    top2 = [i["id"] for i in r["items"][:2]]
    check(set(top2) == {"kb-ai-face", "kb-ai-voice"}, f"命中最多的排前（实际 {top2}）")

    r2 = asyncio.run(api.kb(tags="screen_share"))
    check([i["id"] for i in r2["items"]] == ["kb-share-screen"], "单标签过滤")

    old = api._KB_PATH
    try:
        api._KB_PATH = Path(tempfile.mkdtemp()) / "nope.json"
        r3 = asyncio.run(api.kb(tags=None))
        check(r3["items"] == [], "文件不存在 → items=[] 而不是 500")
        check("note" in r3, "并给出 note 说明为什么空")
    finally:
        api._KB_PATH = old
        api._KB_CACHE["mtime"] = None


def main() -> int:
    test_level_of()
    test_ledger()
    test_stats_shape()
    test_kb()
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
