"""把识别线的两个模型从开发位置拷到 `素材与源码\\models\\face\\`（方案 B 的包根布局）。

为什么需要这一步（2026-12-08 21:40 的结论，2号 21:05 已批）：
    `generated_scorer._resolve()` 只认 `SHENYING_MODELS\\face\\<name>`；而 launcher 一旦强设
    `SHENYING_MODELS`，**开发机原来"能用"就因为回退到仓库路径的巧合**会立刻消失。
    所以顺序必须是"模型先到位，再改 launcher"，否则等于用一个真 bug 换掉一个假绿。

用法：
    python 素材与源码\\tools\\prepare_models_dir.py            # 拷（已一致则跳过）
    python 素材与源码\\tools\\prepare_models_dir.py --check     # 只校验，不拷、不建目录
    python 素材与源码\\tools\\prepare_models_dir.py --dry-run   # 只打印计划

退出码：
    0  两个文件都到位且 SHA 前 8 位一致
    2  源文件缺失（打包/发版应当在这里失败）
    3  拷贝后校验不一致（磁盘问题或源被截断）

约定：
  · 只读源：源侧永不写入、永不删除；
  · 目标已存在且"大小 + SHA256 前 8 位"与源一致 → 跳过（幂等，可反复跑）；
  · 不一致 → 覆盖，并打印 `[overwrite]`，不静默；
  · 最后一行固定是 `[models] feat=<bytes> head=<bytes> ok=True`，供 launcher / make_release 抓。
"""

from __future__ import annotations

import argparse
import hashlib
import pathlib
import shutil
import sys

WS = pathlib.Path(__file__).resolve().parents[2]          # 仓库根

#: (目标文件名, 候选源路径按优先级)
SOURCES: dict[str, list[pathlib.Path]] = {
    # CLIP ViT-L/14 主干导出的特征模型：1157 MB，是识别线的全部算力来源
    "gend_feat.onnx": [
        WS / "_对话与产物" / "模型" / "gend_feat.onnx",
    ],
    # 线性判定头：13 KB，阈值 + 权重都在里面
    "face_gen_head.npz": [
        WS / "鉴真基线测试" / "结果" / "验收" / "face_gen_head.npz",
    ],
}

DEFAULT_DST = WS / "素材与源码" / "models" / "face"


def sha8(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:8]


def same(a: pathlib.Path, b: pathlib.Path) -> bool:
    """大小相同且 SHA256 前 8 位相同，才算"同一份"。"""
    return a.is_file() and b.is_file() and a.stat().st_size == b.stat().st_size and sha8(a) == sha8(b)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dst", default=str(DEFAULT_DST), help="目标目录（默认 素材与源码\\models\\face）")
    ap.add_argument("--check", action="store_true", help="只校验目标，不拷贝、不建目录")
    ap.add_argument("--dry-run", action="store_true", help="只打印计划")
    args = ap.parse_args()

    dst = pathlib.Path(args.dst)
    plan: list[tuple[str, pathlib.Path, pathlib.Path, str]] = []
    missing: list[str] = []

    for name, cands in SOURCES.items():
        src = next((p for p in cands if p.is_file()), None)
        if src is None:
            missing.append(f"{name}（找过：{', '.join(str(p) for p in cands)}）")
            continue
        tgt = dst / name
        if same(src, tgt):
            state = "skip"
        elif tgt.exists():
            state = "overwrite"
        else:
            state = "copy"
        plan.append((name, src, tgt, state))

    if missing:
        for m in missing:
            print(f"[FAIL] 缺源文件：{m}")
        return 2

    if args.dry_run:
        for name, src, tgt, state in plan:
            print(f"[plan] {state:9s} {name}  {src.stat().st_size / (1 << 20):.1f} MiB  → {tgt}")
        return 0

    if args.check:
        bad = [(n, s, t) for n, s, t, _ in plan if not same(s, t)]
        if bad:
            for n, s, t in bad:
                print(f"[FAIL] 不一致或缺失：{n}（源 {sha8(s)} / 目标 {'缺' if not t.exists() else sha8(t)}）")
            return 3
        sizes = {n: t.stat().st_size for n, _, t, _ in plan}
        print(f"[models] feat={sizes['gend_feat.onnx']} head={sizes['face_gen_head.npz']} ok=True")
        return 0

    dst.mkdir(parents=True, exist_ok=True)
    for name, src, tgt, state in plan:
        if state == "skip":
            print(f"[skip]      {name}（{tgt.stat().st_size / (1 << 20):.1f} MiB，SHA {sha8(tgt)} 一致）")
        else:
            print(f"[{state}]  {name}  {src.stat().st_size / (1 << 20):.1f} MiB …", flush=True)
            shutil.copy2(src, tgt)
            if not same(src, tgt):
                print(f"[FAIL] 拷贝后校验不一致：{name}（源 {sha8(src)} / 目标 {sha8(tgt)}）")
                return 3

    sizes = {n: t.stat().st_size for n, _, t, _ in plan}
    print(f"[models] feat={sizes['gend_feat.onnx']} head={sizes['face_gen_head.npz']} ok=True")
    return 0


if __name__ == "__main__":
    sys.exit(main())
