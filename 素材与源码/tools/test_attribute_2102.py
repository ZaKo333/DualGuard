# -*- coding: utf-8 -*-
"""`tools/attribute_2102.py` 的自测：样本不足要出 JSON 且返回 0，样本够要算对。

跑的是一条真路径：先在临时目录里**造两份 dump**（结构照 recheck_dump 的真实输出），
再让脚本去读，检查 JSON 里的计数与 status。不 mock 文件系统，因为这里最容易错的就是
"读到一半路径不对"。
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools import attribute_2102 as A  # noqa: E402

TMP = ROOT / "out" / "_tmp_2102"
ok_n = 0
fail: list[str] = []


def check(cond: bool, name: str) -> None:
    global ok_n
    if cond:
        ok_n += 1
        print(f"  [OK] {name}")
    else:
        fail.append(name)
        print(f"  [FAIL] {name}")


def make_dump(root: Path, name: str, category: str, frames: int, faces: int,
              rotations: dict[str, bool], reason: str, latency: int) -> None:
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    per = [{"face": i < faces, "rotations": rotations, "picked_rotation": 0,
            "face_box": [1, 2, 3, 4] if i < faces else None, "crop_ok": i < faces,
            "category": category} for i in range(frames)]
    (d / "verdict.json").write_text(json.dumps(
        {"category": category, "per_frame": per, "picked_rotation": 0,
         "face": faces > 0}, ensure_ascii=False), encoding="utf-8")
    (d / "outcome.json").write_text(json.dumps(
        {"reason": reason, "latency_ms": latency, "verdict": "invalid"}, ensure_ascii=False), encoding="utf-8")


def main() -> int:
    print("== 1. 空目录：出 JSON、status=insufficient、返回 0 ==")
    if TMP.exists():
        shutil.rmtree(TMP)
    TMP.mkdir(parents=True)
    out = TMP / "batch.json"
    rc = A.main(["--dir", str(TMP), "--out", str(out), "--need", "10"])
    check(rc == 0, "空目录返回 0（不是异常退出）")
    check(out.exists(), "空目录也写出了 JSON")
    data = json.loads(out.read_text(encoding="utf-8"))
    check(data["status"] == "insufficient", "status=insufficient")
    check(data["sampled"] == 0 and data["missing"] == 10, "sampled=0 / missing=10")
    check(bool(data.get("how_to_collect")), "带了'怎么攒样本'的指引")

    print("== 2. 两个样本：类别与帧数算对 ==")
    make_dump(TMP, "s1", "A", frames=6, faces=0,
              rotations={"0": False, "90": False, "270": False}, reason="code=2102 未检测到人脸", latency=180)
    make_dump(TMP, "s2", "C", frames=6, faces=6,
              rotations={"0": True, "90": False, "270": False}, reason="code=2102 未检测到人脸", latency=240)
    out2 = TMP / "batch2.json"
    rc = A.main(["--dir", str(TMP), "--out", str(out2), "--need", "2"])
    check(rc == 0, "样本够也返回 0")
    d2 = json.loads(out2.read_text(encoding="utf-8"))
    check(d2["status"] == "ok", "need=2 时 status=ok")
    check(d2["sampled"] == 2 and d2["frames"] == 12, "sampled=2 / frames=12")
    check(d2["by_category"]["A"] == 1 and d2["by_category"]["C"] == 1, "A/C 各 1")
    check(d2["all_frames_no_face"] == 1, "整批没脸的样本 = 1")
    check(d2["by_rotation"].get("0") == 6, "朝向统计只数'检出'的帧（0° 共 6）")
    check(d2["latency_ms"]["median"] == 210, "延迟中位数 210（180 与 240 之间）")
    check(any("B 类" in n for n in d2["notes"]), "notes 里写明 B 类会很少")
    check(len(d2["samples"]) == 2 and d2["samples"][0]["id"] in {"s1", "s2"}, "samples 明细在")

    print("== 3. 坏样本目录：读不出来就跳过，不崩 ==")
    bad = TMP / "broken"
    bad.mkdir()
    (bad / "verdict.json").write_text("{ 这不是 JSON", encoding="utf-8")
    out3 = TMP / "batch3.json"
    rc = A.main(["--dir", str(TMP), "--out", str(out3), "--need", "1"])
    check(rc == 0, "有坏目录也不崩")
    d3 = json.loads(out3.read_text(encoding="utf-8"))
    check(d3["sampled"] == 2, "坏样本没被算进去（仍是 2）")

    shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n{'通过' if not fail else '失败'} {ok_n}/{ok_n + len(fail)}")
    if fail:
        print("失败项：" + "；".join(fail))
    return 0 if not fail else 1


if __name__ == "__main__":
    raise SystemExit(main())
