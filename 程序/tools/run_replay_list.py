"""按隔壁出的 `回灌清单-40条.csv` 生成 D0~D3 四档派生视频。

分档口径见 `设计与开发文档\03-模型与数据\02-数据与档位.md`：
    D0  会议原样（只重封装，不解码）
    D1  x264 CRF20（同分辨率、同帧率，只压一次）
    D2  0.5× 缩放再放大（模拟分辨率被砍）
    D3  x264 CRF28（比 D1 更狠的压缩）

为什么用 ffmpeg 而不是 OpenCV：OpenCV 的 VideoWriter 给不出 CRF 语义，
也控制不了 GOP/preset，做出来的"档位"没法跟隔壁的编码约定对齐。

用法：
    python tools/run_replay_list.py --dry-run              # 只打印命令
    python tools/run_replay_list.py                        # 生成 40 条
    python tools/run_replay_list.py --only D2 --limit 4    # 只做某档、只做前几个源
    python tools/run_replay_list.py --force                # 覆盖已存在的输出

产出：
    <项目>/鉴真基线测试/视频/D0..D3/<out_file>
    <项目>/鉴真基线测试/结果/回灌-编码实测.csv   （时长/帧数/码率/字节数）

注意：D0 用 `-c copy` 重封装，不重编码——它的码率应当与原始 mp4 一致；
如果 D0 的码率跟原始差很多，说明源文件本身不是 H.264，得先确认。
"""

from __future__ import annotations

import argparse
import csv
import subprocess
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[2]
LIST = BASE / "鉴真基线测试" / "结果" / "回灌清单-40条.csv"
OUT_ROOT = BASE / "鉴真基线测试" / "视频"
MEASURE = BASE / "鉴真基线测试" / "结果" / "回灌-编码实测.csv"


def ffmpeg_exe() -> str:
    try:
        import imageio_ffmpeg
    except ImportError:
        raise SystemExit(
            "没有 ffmpeg。装一个静态版：\n"
            "    python -m pip install imageio-ffmpeg"
        )
    return imageio_ffmpeg.get_ffmpeg_exe()


def probe(ffm: str, path: Path) -> dict:
    """用 ffmpeg -i 的 stderr 抓时长/帧率；拿不到就给 None，不猜。"""
    import re

    p = subprocess.run([ffm, "-hide_banner", "-i", str(path)],
                       capture_output=True, text=True, encoding="utf-8", errors="ignore")
    txt = p.stderr
    dur = None
    m = re.search(r"Duration: (\d+):(\d+):(\d+\.\d+)", txt)
    if m:
        h, mi, s = int(m.group(1)), int(m.group(2)), float(m.group(3))
        dur = h * 3600 + mi * 60 + s
    fps = None
    m = re.search(r"(\d+(?:\.\d+)?) fps", txt)
    if m:
        fps = float(m.group(1))
    w = hgt = None
    m = re.search(r"Video: .*?(\d{2,5})x(\d{2,5})", txt)
    if m:
        w, hgt = int(m.group(1)), int(m.group(2))
    return {"duration": dur, "fps": fps, "width": w, "height": hgt}


def build_cmd(ffm: str, src: Path, dst: Path, tier: str, info: dict) -> list[str]:
    base = [ffm, "-hide_banner", "-loglevel", "error", "-y", "-i", str(src)]
    # 音频一律原样带走：这一批要评的是"视频链路对分数的影响"，音频变了就说不清。
    audio = ["-c:a", "copy"]
    if tier == "D0":
        return base + ["-c", "copy"] + audio + [str(dst)]
    if tier == "D1":
        return base + ["-c:v", "libx264", "-crf", "20", "-preset", "medium",
                       "-pix_fmt", "yuv420p"] + audio + [str(dst)]
    if tier == "D3":
        return base + ["-c:v", "libx264", "-crf", "28", "-preset", "medium",
                       "-pix_fmt", "yuv420p"] + audio + [str(dst)]
    if tier == "D2":
        w, h = info.get("width"), info.get("height")
        if not w or not h:
            raise SystemExit(f"D2 需要原始分辨率，探测失败：{src}")
        # 先缩一半再放大回原尺寸：模拟"上游只收到低分辨率"的链路，
        # 而不是真的把输出做成小图（那样下游还得再放一次，两次插值不可比）。
        vf = f"scale={max(2, w // 2)}:{max(2, h // 2)},scale={w}:{h}"
        return base + ["-vf", vf, "-c:v", "libx264", "-crf", "20", "-preset", "medium",
                       "-pix_fmt", "yuv420p"] + audio + [str(dst)]
    raise SystemExit(f"未知档位：{tier}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", default=str(LIST))
    ap.add_argument("--only", default="", help="只做某一档，如 D2")
    ap.add_argument("--limit", type=int, default=0, help="每个源最多做几条（调试用）")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    rows = list(csv.DictReader(Path(args.list).open(encoding="utf-8-sig")))
    if args.only:
        rows = [r for r in rows if r["tier"] == args.only]
    if args.limit:
        seen: dict[str, int] = {}
        kept = []
        for r in rows:
            k = r["source_id"]
            if seen.get(k, 0) >= args.limit:
                continue
            seen[k] = seen.get(k, 0) + 1
            kept.append(r)
        rows = kept
    if not rows:
        print("清单是空的")
        return 1

    ffm = ffmpeg_exe()
    print(f"ffmpeg: {ffm}")
    print(f"待生成 {len(rows)} 条")

    out_rows = []
    for i, r in enumerate(rows, 1):
        src = BASE / r["source_file"]
        if not src.exists():
            print(f"[{i}/{len(rows)}] 源缺失：{src}")
            continue
        tier = r["tier"]
        dst = OUT_ROOT / tier / r["out_file"]
        info = probe(ffm, src)
        cmd = build_cmd(ffm, src, dst, tier, info)
        tag = f"[{i}/{len(rows)}] {tier} {r['group']:<4} {r['out_file']}"
        if args.dry_run:
            print(tag + " :: " + " ".join(cmd[6:]))
            continue
        if dst.exists() and not args.force:
            print(tag + " 已存在，跳过（--force 覆盖）")
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            p = subprocess.run(cmd, capture_output=True, text=True,
                              encoding="utf-8", errors="ignore")
            if p.returncode != 0:
                print(tag + f" 失败：{p.stderr.strip()[:200]}")
                continue
            print(tag + " ok")
        # 实测：字节数 ÷ 时长 = 真实码率。隔壁提醒过"码率要记实测值"，别用命令里的 CRF 反推。
        got = probe(ffm, dst)
        size = dst.stat().st_size
        dur = got["duration"] or info["duration"] or 0
        out_rows.append({
            "tier": tier,
            "group": r["group"],
            "person": r["person"],
            "out_file": r["out_file"],
            "transform": r["transform"],
            "pair_key": r["pair_key"],
            "src_kbps": round(size * 8 / dur / 1000, 1) if dur else "",
            "src_bytes": size,
            "duration": round(dur, 2),
            "width": got["width"] or "",
            "height": got["height"] or "",
        })

    if args.dry_run:
        return 0
    if out_rows:
        MEASURE.parent.mkdir(parents=True, exist_ok=True)
        with MEASURE.open("w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=list(out_rows[0].keys()))
            w.writeheader()
            w.writerows(out_rows)
        print(f"\n实测表：{MEASURE}")
        by = {}
        for r in out_rows:
            by.setdefault(r["tier"], []).append(r["src_kbps"])
        for t in sorted(by):
            v = [x for x in by[t] if x != ""]
            if v:
                print(f"  {t} 码率中位 {sorted(v)[len(v)//2]:.1f} kbps（n={len(v)}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
