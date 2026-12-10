"""整理 `鉴真基线测试\\视频\\R1`：把哈希文件名改成能读的规范名，并留对照表。

为什么必须改名：这批文件是从网站/手机直接存下来的，名字是 `fdf01e04….mp4`。
三个月后没人能从名字判断"这条是几秒、是照片还是视频、是第几条"，
而 manifest、台账、设计文档里全都在引用它——所以改名 + 留映射是硬要求。

命名规范（与 `record_take.py` 的 `L0-real--NN_scene-pNN` 同族）：

| 类别 | 新名 | 说明 |
|---|---|---|
| 拍屏视频 | `R1-recapture-phone-NN_screen.mp4` | NN 按**时长升序**编号，短的在前面 |
| 屏幕内容原图 | `R1-source-photo-NN.jpg` | 我用来全屏显示、供手机拍摄的那几张（`_720` 后缀不代表分辨率，实测都是 1080×1920） |

产物：
- 文件改名（`--apply` 才执行，默认只打印计划）
- `R1\\改名对照.csv`：旧名 → 新名 → 时长/尺寸，供追溯
- 同步改写 `结果\\manifest_r1.csv` 的 `file` 列

用法：
  python tools/organize_r1.py            # 干跑，看计划
  python tools/organize_r1.py --apply    # 真改
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import shutil
import sys
from pathlib import Path

import cv2

ROOT = Path(__file__).resolve().parent.parent
# 直接 `python tools\xxx.py` 时 sys.path[0] 是 tools\，得手动补仓库根，
# 否则 import shared.* 会 ModuleNotFoundError（本项目踩过一次）。
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from shared.imgio import imread  # noqa: E402  （中文路径安全的读图）

BASE = ROOT.parent / "鉴真基线测试"
R1 = BASE / "视频" / "R1"
MANIFEST = BASE / "结果" / "manifest_r1.csv"
MAP_CSV = R1 / "改名对照.csv"

HASHY = re.compile(r"^[0-9a-f]{16,}(_\d+)?\.(mp4|jpg)$", re.I)


def probe_seconds(p: Path) -> float:
    cap = cv2.VideoCapture(str(p))
    try:
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        n = float(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0.0)
        return round(n / fps, 2) if fps > 0 else 0.0
    finally:
        cap.release()


def image_size(p: Path) -> tuple[int, int]:
    im = imread(p)
    return (0, 0) if im is None else (int(im.shape[1]), int(im.shape[0]))


def build_plan() -> tuple[list[dict], list[str]]:
    vids = sorted(p for p in R1.iterdir() if p.suffix.lower() == ".mp4")
    jpgs = sorted(p for p in R1.iterdir() if p.suffix.lower() == ".jpg")
    plan: list[dict] = []
    warns: list[str] = []

    # --- 视频：按时长升序编号（同长度按原名，保证两次运行结果一致）---
    vinfo = [(probe_seconds(p), p.name, p) for p in vids]
    vinfo.sort(key=lambda t: (t[0], t[1]))
    for i, (secs, old, p) in enumerate(vinfo, start=1):
        plan.append({"kind": "video", "old": old, "new": f"R1-recapture-phone-{i:02d}_screen.mp4",
                     "seconds": secs, "pixels": ""})
        if secs <= 0:
            warns.append(f"{old}: 读不出时长（可能是坏文件）")

    # --- 图片：统一编号 ---
    # 交付里有一半文件名带 `_720` 后缀，但实测**都是 1080×1920**——
    # 那个后缀是下载站的分辨率标记，不代表这张图真的是 720 版。
    # 所以不按后缀分类（那会造出一个不存在的"缩图"类别），只按原名排序编号。
    for i, p in enumerate(sorted(jpgs, key=lambda x: x.name), start=1):
        w, h = image_size(p)
        plan.append({"kind": "photo", "old": p.name, "new": f"R1-source-photo-{i:02d}.jpg",
                     "seconds": "", "pixels": f"{w}x{h}"})

    # 已经是规范名的跳过，避免二次运行把新名再套一层
    for item in plan:
        if not HASHY.match(item["old"]):
            item["skip"] = True
    return plan, warns


def sync_manifest(mapping: list[dict]) -> bool:
    """把 manifest 的 `file` 列换成新名。返回是否真的改过。

    坑：这批 csv 是 Excel/PowerShell 存的，**带 BOM**——用 `utf-8` 读进来
    第一列的键是 `\\ufefffile` 而不是 `file`，`r["file"]` 直接 KeyError。
    所以读一律 `utf-8-sig`，写仍用 `utf-8`（不给自己再埋一个 BOM）。
    """
    if not MANIFEST.exists() or not mapping:
        return False
    renamed = {m["old"]: m["new"] for m in mapping}
    with MANIFEST.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        return False
    fields = list(rows[0].keys())
    hit = 0
    for r in rows:
        old = r.get("file") or ""
        if old in renamed:
            r["file"] = renamed[old]
            hit += 1
    with MANIFEST.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)
    print(f"[OK] manifest 的 file 列更新 {hit}/{len(rows)} 行")
    return hit > 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真的改名（默认只打印）")
    ap.add_argument("--sync-manifest", action="store_true",
                    help="只按已有 改名对照.csv 同步 manifest（改名已做过时用）")
    args = ap.parse_args()

    if not R1.exists():
        print(f"[FAIL] 找不到 {R1}")
        return 2

    if args.sync_manifest:
        if not MAP_CSV.exists():
            print(f"[FAIL] 找不到 {MAP_CSV}")
            return 2
        with MAP_CSV.open(encoding="utf-8-sig", newline="") as f:
            mapping = list(csv.DictReader(f))
        sync_manifest(mapping)
        return 0

    plan, warns = build_plan()
    todo = [p for p in plan if not p.get("skip")]
    if not todo:
        print("[OK] 已经没有需要改名的文件（全部是规范名）")
        if MAP_CSV.exists():
            print(f"     如需同步 manifest：--sync-manifest（对照表 {MAP_CSV.name}）")
        return 0

    print(f"{'旧名':<44} {'新名':<36} {'时长':>7}  像素")
    print("-" * 100)
    for p in todo:
        print(f"{p['old']:<44} {p['new']:<36} {str(p['seconds']):>7}  {p['pixels']}")

    if not args.apply:
        print(f"\n[干跑] 共 {len(todo)} 个文件待改名；加 --apply 执行。")
        return 0

    mapping: list[dict] = []
    for p in todo:
        src, dst = R1 / p["old"], R1 / p["new"]
        if dst.exists():
            print(f"[SKIP] 目标已存在，跳过：{p['new']}")
            continue
        shutil.move(str(src), str(dst))
        mapping.append({"old": p["old"], "new": p["new"], "kind": p["kind"],
                        "seconds": p["seconds"], "pixels": p["pixels"]})

    with MAP_CSV.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["old", "new", "kind", "seconds", "pixels"])
        w.writeheader()
        w.writerows(mapping)

    # 同步 manifest 的 file 列
    sync_manifest(mapping)

    print(f"[OK] 改名 {len(mapping)} 个，对照表 {MAP_CSV}")
    write_sidecars(mapping)
    for w_ in warns:
        print("  警告：", w_)
    return 0


def write_sidecars(mapping: list[dict]) -> None:
    """给每个 R1 视频补一个 sidecar，让 `build_splits.py` 能自动收进 `aux_units`。

    不做的话，台账写着"R1 在 splits.json 里作 aux_units"就是一句空话——
    build_splits 只认 `视频/<档位>/*.json`，R1 目录里一个 json 都没有。
    R1 不分段（整条一段），person 固定 `recap`：它不是人，绝不进 LOOCV 的 train/test。
    """
    n = 0
    for m in mapping:
        if m["kind"] != "video":
            continue
        if not m["new"].lower().endswith(".mp4"):
            continue
        secs = float(m["seconds"] or 0.0)
        # 段号必须逐条不同，否则 15 条 R1 会算出同一个 unit id
        # （id = grade-kind-person-segment），互相覆盖成 1 条——这个坑真踩过。
        mm = re.search(r"-(\d+)_screen", m["new"])
        idx = int(mm.group(1)) if mm else 1
        doc = {
            "name": Path(m["new"]).stem,
            "person": "recap",
            "kind": "recapture",
            "grade": "R1",
            "seconds": secs,
            "video": {"file": m["new"]},
            "segments": [{"index": idx, "start_s": 0.0, "end_s": secs}],
            "source": "phone-camera-on-monitor",
            "renamed_from": m["old"],
            "note": "屏幕翻拍（手机拍显示器上的 AI 人像）；不分段，只作 aux 单元",
        }
        p = R1 / (Path(m["new"]).stem + ".json")
        p.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        n += 1
    if n:
        print(f"[OK] 补 sidecar {n} 个（供 build_splits 收进 aux_units）")


if __name__ == "__main__":
    raise SystemExit(main())
