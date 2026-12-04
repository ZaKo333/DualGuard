"""判定头的验收用例：把"这个轴能不能交"变成可复跑的一组断言。

六条用例，全部只看对外契约（`generated_head.analyze` 的返回），不摸内部：
    1 正常 AI 人脸补丁      → suspected 且 score > 0
    2 正常真人补丁          → clear 且 score < 0
    3 补丁短边 < 200        → not_supported（理由带 patch_too_small）
    4 输入损坏（None/空/灰度/1px）→ not_supported，不抛异常
    5 纯背景块              → 记录实际行为（**已知局限**：会给高分，所以必须靠"补丁里有没有脸"这一闸门）
    6 延迟：本机 8 线程下逐张耗时 p50/p95

用法：
    python accept_generated_axis.py
产物：
    鉴真基线测试\\结果\\验收\\accept-generated-axis.json
退出码：全部通过 0，有失败 1。
"""
from __future__ import annotations

import json
import statistics
import sys
import time
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import score_generated as sg  # noqa: E402

sys.path.insert(0, str(sg.WS / "素材与源码/server/core/face"))
import generated_head as gh  # noqa: E402


def pick_rows() -> tuple[list[dict], list[dict]]:
    rows = sg.build_rows(0)
    gens = [r for r in rows if r["label"] == "gen"]
    reals = [r for r in rows if r["label"] == "real"]
    return gens[:: max(1, len(gens) // 40)][:40], reals[:: max(1, len(reals) // 40)][:40]


def main() -> int:
    ok, why = gh.autoload("enforce")
    print("[head]", ok, why, flush=True)
    if not ok:
        print("!! 判定头加载失败，验收无从谈起")
        return 1
    det = sg.FaceDet()
    gens, reals = pick_rows()
    cases: list[dict] = []

    def judge(name: str, expect: str, got: str, detail: str, ok_: bool) -> None:
        cases.append({"case": name, "expect": expect, "got": got,
                      "detail": detail, "pass": bool(ok_)})
        print(f"[{'OK ' if ok_ else 'FAIL'}] {name}: 期望 {expect} / 实得 {got}  {detail}",
              flush=True)

    # 1 / 2 正常补丁
    for name, rows, want in (("1 AI 人脸补丁", gens, "suspected"), ("2 真人补丁", reals, "clear")):
        states, scores = [], []
        for r in rows:
            img = sg.imread(r["path"])
            if img is None:
                continue
            box = det.detect(img)
            if not box:
                continue
            patch = sg.face_patch(img, max(box, key=lambda b: b[2] * b[3]))
            if patch is None:
                continue
            o = gh.analyze(sg.jpeg_roundtrip(patch))
            states.append(o["state"])
            scores.append(o["score"])
        hit = sum(1 for s in states if s == want)
        med = statistics.median(scores) if scores else float("nan")
        judge(name, f"全部 {want}", f"{hit}/{len(states)} 为 {want}",
              f"n={len(states)} 中位 {med:+.2f}", hit == len(states) and len(states) >= 20)

    # 3 小补丁
    src = None
    for r in reals:
        img = sg.imread(r["path"])
        if img is None:
            continue
        box = det.detect(img)
        if not box:
            continue
        src = sg.face_patch(img, max(box, key=lambda b: b[2] * b[3]))
        if src is not None:
            break
    if src is not None:
        small = cv2.resize(src, (160, 160), interpolation=cv2.INTER_AREA)
        o = gh.analyze(sg.jpeg_roundtrip(small))
        judge("3 补丁 160px", "not_supported", o["state"], o["reason"],
              o["state"] == "not_supported")

    # 4 损坏输入
    bad = {"None": None, "空数组": np.zeros((0, 0, 3), np.uint8),
           "灰度": np.full((300, 300), 128, np.uint8), "1px": np.zeros((1, 1, 3), np.uint8)}
    for k, v in bad.items():
        try:
            o = gh.analyze(v)
            judge(f"4 损坏输入 {k}", "not_supported", o["state"], o["reason"],
                  o["state"] == "not_supported")
        except Exception as e:                                     # noqa: BLE001
            judge(f"4 损坏输入 {k}", "不抛异常", f"抛了 {type(e).__name__}", str(e), False)

    # 5 纯背景块（记录行为，不算失败——闸门在调用方）
    if src is not None:
        frame = np.zeros((720, 1280, 3), np.uint8)
        frame[:] = (40, 44, 48)
        o = gh.analyze(sg.jpeg_roundtrip(frame))
        cases.append({"case": "5 纯背景块", "expect": "（已知局限）高分",
                      "got": f"{o['state']} {o['score']:+.2f}" if o["score"] is not None else o["state"],
                      "detail": "调用方必须先确认补丁里有脸", "pass": True})
        print(f"[note] 5 纯背景块: {o['state']} {o['score']}", flush=True)

    # 6 延迟
    times = []
    if src is not None:
        patch = sg.jpeg_roundtrip(src)
        for _ in range(7):                                          # 第 1 次含预热
            t0 = time.perf_counter()
            gh.analyze(patch)
            times.append((time.perf_counter() - t0) * 1000)
        times = times[1:]
        p50 = statistics.median(times)
        p95 = max(times)
        judge("6 延迟", "p50 < 800ms", f"p50 {p50:.0f}ms / max {p95:.0f}ms",
              f"n={len(times)} 线程 {gh.__dict__.get('THREADS', 'n/a')}", p50 < 800)

    passed = sum(1 for c in cases if c["pass"])
    res = {"head": gh.snapshot(), "cases": cases,
           "passed": passed, "total": len(cases), "all_pass": passed == len(cases)}
    (sg.OUT_DIR / "accept-generated-axis.json").write_text(
        json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n[summary] {passed}/{len(cases)} 通过 → "
          f"{sg.OUT_DIR / 'accept-generated-axis.json'}", flush=True)
    return 0 if passed == len(cases) else 1


if __name__ == "__main__":
    raise SystemExit(main())
