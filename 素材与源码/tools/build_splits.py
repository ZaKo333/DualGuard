"""生成 `鉴真基线测试\\splits.json`——两边共用的划分契约。

为什么要脚本而不是手写：明天起会不断加进 L1/L2 派生版、换脸/换声假样本，
手写必然漂移。**每次加数据就重跑本脚本**，所有人的折号才保证同源。

契约（与隔壁 2026-11-30 20:35 回信一致）：
- 划分单元 = `(person, segment, grade)`，**不是帧**；
- `leave-one-person-out`：每人整块落进某一折的 test，绝不跨折；
- 同段不同档必然同折（因为折是按人切的，天然满足，脚本仍做断言）；
- `derived_from`：派生版（L1/L2 磨皮）指向同人同段的 L0 unit id，L0 为 null；
- 统计单元 = 批（8 帧），`batches_per_unit` 由段长 × 采样率算出来。

用法：
  python tools/build_splits.py            # 写文件 + 打印摘要
  python tools/build_splits.py --check    # 只校验现有 splits.json 与磁盘是否一致
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASE = ROOT.parent / "鉴真基线测试"
VIDEO = BASE / "视频"
OUT = BASE / "splits.json"

GRADES = ("L0", "L1", "L2")  # 依次为"原始 / 轻磨皮 / 重磨皮+降噪"
BASE_GRADE = "L0"
BATCH_FRAMES = 8
FPS_IN_VIDEO = 12.0  # record_take.py 请求的帧率；批数按它估，实际以解码为准


def unit_id(grade: str, kind: str, person: str, segment: int) -> str:
    return f"{grade}-{kind}-{person}-s{segment}"


def collect() -> tuple[list[dict], list[dict], list[str]]:
    """扫 sidecar → (主单元, 辅助单元(翻拍等), 警告)。"""
    units: list[dict] = []
    aux: list[dict] = []
    warns: list[str] = []

    for grade_dir in sorted(p for p in VIDEO.glob("*") if p.is_dir()):
        grade = grade_dir.name
        for js in sorted(grade_dir.glob("*.json")):
            try:
                meta = json.loads(js.read_text(encoding="utf-8"))
            except Exception as exc:  # sidecar 坏了不该静默跳过
                warns.append(f"{js.name}: sidecar 解析失败 {exc}")
                continue
            person = str(meta.get("person") or "").strip()
            kind = str(meta.get("kind") or "").strip()
            segs = meta.get("segments") or []
            # 翻拍样本（R*）走 record_clip.py，sidecar 里没有 person/kind/segments：
            # 它不是"人"的样本，进不了 LOOCV，只作为屏摄检测的辅助单元。
            if grade.startswith("R"):
                kind = kind or "recapture"
                person = person or "recap"
                if not segs:
                    secs = float(meta.get("seconds") or 0.0)
                    segs = [{"index": 1, "start_s": 0.0, "end_s": secs}]
            if not person or not kind or not segs:
                warns.append(f"{js.name}: 缺 person/kind/segments，跳过")
                continue
            derived = meta.get("derived_from")
            for s in segs:
                secs = float(s["end_s"]) - float(s["start_s"])
                u = {
                    "id": unit_id(grade, kind, person, int(s["index"])),
                    "person": person,
                    "segment": int(s["index"]),
                    "grade": grade,
                    "kind": kind,
                    "role": "real" if kind == "real" else kind,
                    "derived_from": None,
                    "source_id": meta.get("name", js.stem),
                    "clip": str((grade_dir / (meta.get("video", {}).get("file") or "")).relative_to(BASE))
                    if meta.get("video", {}).get("file")
                    else None,
                    "t_start": float(s["start_s"]),
                    "t_end": float(s["end_s"]),
                    "seconds": round(secs, 2),
                    "batches_per_unit": max(1, int(secs * FPS_IN_VIDEO // BATCH_FRAMES)),
                    "face_px": meta.get("face_px"),
                }
                if grade in GRADES and kind == "real":
                    # 派生版（L1/L2）指向同人同段的 L0；缺字段就按命名推断
                    if grade != BASE_GRADE:
                        u["derived_from"] = derived or unit_id(BASE_GRADE, kind, person, int(s["index"]))
                    units.append(u)
                else:
                    aux.append(u)

    return units, aux, warns


def build_folds(units: list[dict]) -> list[dict]:
    """按人留一折。fold 号按 person 排序，保证两次生成结果稳定。"""
    persons = sorted({u["person"] for u in units})
    folds = []
    for i, test_person in enumerate(persons):
        test = [u["id"] for u in units if u["person"] == test_person]
        train = [u["id"] for u in units if u["person"] != test_person]
        folds.append({
            "fold": i,
            "test_persons": [test_person],
            "test": sorted(test),
            "train": sorted(train),
            "n_test": len(test),
            "n_train": len(train),
        })
    return folds


def validate(units: list[dict], folds: list[dict]) -> list[str]:
    """任何一条不满足就报错——宁可生成失败，也不要放一份错的划分出去。"""
    errs: list[str] = []
    ids = [u["id"] for u in units]
    if len(ids) != len(set(ids)):
        errs.append("unit id 有重复")
    seen_test: dict[str, int] = {}
    for f in folds:
        inter = set(f["test"]) & set(f["train"])
        if inter:
            errs.append(f"fold {f['fold']}: test 与 train 交叉 {sorted(inter)[:3]}")
        for uid in f["test"]:
            if uid in seen_test:
                errs.append(f"{uid} 同时出现在 fold {seen_test[uid]} 与 {f['fold']} 的 test")
            seen_test[uid] = f["fold"]
    if set(seen_test) != set(ids):
        errs.append("有 unit 没被任何 fold 覆盖，或有 fold 引用了不存在的 unit")
    # 同人同段不同档必须同折
    by_ps: dict[tuple[str, int], set[int]] = defaultdict(set)
    for f in folds:
        for uid in f["test"]:
            u = next(x for x in units if x["id"] == uid)
            by_ps[(u["person"], u["segment"])].add(f["fold"])
    for key, fs in by_ps.items():
        if len(fs) > 1:
            errs.append(f"person={key[0]} segment={key[1]} 被切到多折 {sorted(fs)}")
    return errs


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="只校验现有文件")
    args = ap.parse_args()

    units, aux, warns = collect()
    if not units:
        print("[FAIL] 没扫到任何主单元（看 视频/<档位>/*.json 是否存在）")
        return 2
    folds = build_folds(units)
    errs = validate(units, folds)

    persons = sorted({u["person"] for u in units})
    grades = sorted({u["grade"] for u in units})
    doc = {
        "version": "1.0",
        "generated_by": "tools/build_splits.py",
        "policy": {
            "principal": "leave-one-person-out",
            "n_folds": len(folds),
            "unit": "person × segment × grade",
            "stat_unit": f"batch({BATCH_FRAMES} frames)",
            "metrics": ["FPR@TPR=95%", "BPCER@FPR=1%"],
            "rules": [
                "同一 person 的全部样本落在同一折，绝不跨集合",
                "同段不同档（L0/L1/L2）必然同折",
                "派生版 derived_from 指向同人同段的 L0 unit",
                "p_fake 缺值一律留空，不写 0 / 0.5",
                "少于 3 人不报泛化结论",
            ],
        },
        "counts": {
            "persons": len(persons),
            "grades": grades,
            "units": len(units),
            "aux_units": len(aux),
            "batches": sum(u["batches_per_unit"] for u in units),
        },
        "persons": persons,
        "units": units,
        "aux_units": aux,
        "folds": folds,
    }

    if errs:
        print("[FAIL] 校验不通过：")
        for e in errs:
            print("  -", e)
        return 2

    if args.check:
        if not OUT.exists():
            print("[FAIL] splits.json 不存在")
            return 2
        old = json.loads(OUT.read_text(encoding="utf-8"))
        same = old.get("units") == units and old.get("folds") == folds
        print(("[OK] 与磁盘一致" if same else "[DIFF] 磁盘数据已变，需要重新生成"))
        return 0 if same else 1

    OUT.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"[OK] 已写 {OUT}")
    print(f"     人 {len(persons)}：{', '.join(persons)}")
    print(f"     档位 {grades}　单元 {len(units)}（批 {doc['counts']['batches']}）　辅助单元 {len(aux)}")
    for f in folds:
        print(f"     fold {f['fold']}: test={f['test_persons'][0]}  test {f['n_test']:2d} 条 / train {f['n_train']:2d} 条")
    if warns:
        print("     警告：")
        for w in warns:
            print("       -", w)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
