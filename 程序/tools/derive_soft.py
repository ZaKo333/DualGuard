"""从一条清晰源片派生出多档「软」版本，用于同一人多档软度的标定。

为什么要派生而不是实拍：实测确认了两件事——摄像头改不了采集清晰度、
腾讯会议的美颜不影响清晰度。那就没法在源头上造出"脸够大但画面被抹平"。

但标定真正需要的不是"真实的磨皮"，而是**同一个人、同一光线、只有软度不同**
的对照。派生恰好能做到这一点：方差全被控制住，只剩软度一个自变量。

派生口径（与线上"摄像头磨皮"的关系在报告里必须写清）：
- soft1: gblur σ=0.6        轻
- soft2: 0.5× 缩放再放大回原尺寸 + gblur σ=0.4   中（先丢细节再轻微平滑）
- soft3: 0.4× 缩放再放大 + gblur σ=0.8          重

⚠ 这是"均匀低通"，与摄像头/美颜的"保边滤波"不完全等价：真实磨皮会保留
边缘、抹平皮肤；高斯模糊是连边缘一起抹。所以派生样本**只用来定阈值曲线**，
不用来充当"真实软样本"进主表；真实软样本仍然靠 L0 里的天然软片
（p03/p04/p07）做交叉验证。

用法：
    python tools/derive_soft.py --src ..\\鉴真基线测试\\视频\\B\\B-real--01_src-b01.mp4
    python tools/derive_soft.py --dir ..\\鉴真基线测试\\视频\\B       # 批量
    python tools/derive_soft.py --src x.mp4 --levels soft1,soft2 --no-audio
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT.parent / "鉴真基线测试" / "视频"

# 名称 -> (缩放比, gblur sigma)。缩放比 <1 表示"先缩小再放大"。
LEVELS: dict[str, tuple[float, float]] = {
    "soft1": (1.00, 0.6),
    "soft2": (0.50, 0.4),
    "soft3": (0.40, 0.8),
}


def ffmpeg_exe() -> str:
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # noqa: BLE001
        return "ffmpeg"


def build_filter(scale: float, sigma: float) -> str:
    """先按 scale 缩小再放大回原尺寸，最后 gblur；保持偶数尺寸。"""
    chain = []
    if scale < 1.0:
        chain.append(f"scale=trunc(iw*{scale}/2)*2:trunc(ih*{scale}/2)*2")
        chain.append("scale=trunc(iw/{0}/2)*2:trunc(ih/{0}/2)*2".format(scale))
    if sigma > 0:
        chain.append(f"gblur=sigma={sigma}")
    return ",".join(chain) if chain else "null"


def derive(src: Path, level: str, keep_audio: bool = True) -> Path | None:
    scale, sigma = LEVELS[level]
    # 命名：B-real--01_src-b01.mp4 -> B-real--01_soft1-b01.mp4
    parts = src.stem.split("_", 1)
    if len(parts) != 2 or "-" not in parts[1]:
        print(f"[跳过] 文件名不符合 {{grade}}-{{kind}}--{{index}}_{{scene}}-{{person}}：{src.name}")
        return None
    head, tail = parts
    person = tail.split("-", 1)[-1]
    dst = src.with_name(f"{head}_{level}-{person}.mp4")
    if dst.exists():
        print(f"[跳过] 已存在 {dst.name}")
        return dst

    cmd = [
        ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(src),
        "-vf", build_filter(scale, sigma),
        "-c:v", "libx264", "-preset", "medium", "-crf", "18",
        "-pix_fmt", "yuv420p",
    ]
    cmd += ["-c:a", "copy"] if keep_audio else ["-an"]
    cmd += [str(dst)]
    print(f"[派生] {src.name} -> {dst.name}  (scale {scale} / sigma {sigma})")
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        print(f"  [失败] {r.stderr.strip()[:300]}")
        return None

    # sidecar：继承源的元数据，标注是派生
    sj = src.with_suffix(".json")
    if sj.exists():
        try:
            meta = json.loads(sj.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            meta = {}
        meta["derived_from"] = src.name
        meta["transform"] = {"kind": "derive_soft", "level": level,
                             "downscale": scale, "gblur_sigma": sigma}
        meta["label_scope"] = "derived_soft"      # 与真实软样本区分
        dst.with_suffix(".json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return dst


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", type=Path)
    ap.add_argument("--dir", type=Path)
    ap.add_argument("--levels", default="soft1,soft2,soft3")
    ap.add_argument("--no-audio", action="store_true")
    args = ap.parse_args()

    levels = [x.strip() for x in args.levels.split(",") if x.strip() in LEVELS]
    if not levels:
        print(f"[错误] --levels 只能取 {list(LEVELS)}")
        return 2

    if args.src:
        files = [args.src]
    elif args.dir:
        # 只派生源片（scene=src），跳过已派生过的
        files = sorted(p for p in args.dir.glob("*.mp4")
                       if "_src-" in p.name)
    else:
        print("要么给 --src，要么给 --dir")
        return 2
    if not files:
        print("[提示] 没找到 *_src-* 的源片（先用 record_take.py --scene src 录）")
        return 1

    ok = 0
    for f in files:
        for lv in levels:
            if derive(f, lv, keep_audio=not args.no_audio):
                ok += 1
    print(f"\n[完成] 派生 {ok} 个文件")
    return 0


if __name__ == "__main__":
    sys.exit(main())
