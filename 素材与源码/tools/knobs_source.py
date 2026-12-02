"""knobs_source —— 把"写死在代码里的参数"抽成一张表。

为什么需要：`server.yaml` 里能调的只是常量池的一部分，判定链上真正决定"多久报警、扣多少分"
的系数有一半写在 Python 默认值里（`FusionConfig`、`CaptureConfig`、`GRADE_*`、复核节奏）。
排查时最烦的就是改了 yaml 发现没反应——因为线上根本没读那个键。

输出：`_对话与产物/配置备份/code-params.csv`（param, value, file, line, scope）

用法：
    python tools\\knobs_source.py
    python tools\\knobs_source.py --grep 0.85
"""
from __future__ import annotations

import argparse
import csv
import re
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent
PROJ = SRC.parent
OUT = PROJ / "_对话与产物" / "配置备份" / "code-params.csv"

# (相对 src 的路径, 作用域标签)
TARGETS = [
    ("server/core/fusion.py", "判定/融合"),
    ("server/core/degradation.py", "退化估计"),
    ("server/core/recheck.py", "复核节奏"),
    ("server/core/audio_recheck.py", "音频复核"),
    ("server/core/session.py", "会话/小脸阈值"),
    ("server/core/audio.py", "音频链路"),
    ("client/capture.py", "采集/上行"),
    ("client/pipeline.py", "客户端编排"),
    ("client/roi.py", "ROI 跟随"),
    ("shared/protocol.py", "协议常量"),
]

DATACLASS_FIELD = re.compile(r"^\s{4}([a-z_][a-z0-9_]*)\s*:\s*[A-Za-z_\[\]|., ]+?\s*=\s*(.+?)\s*$")
MODULE_CONST = re.compile(r"^([A-Z][A-Z0-9_]{2,})\s*=\s*(.+?)\s*$")


def scan(path: Path, scope: str) -> list[dict]:
    rows: list[dict] = []
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return rows
    class_name = ""
    for i, line in enumerate(text.splitlines(), 1):
        if line.startswith("class "):
            m = re.match(r"class\s+([A-Za-z_][A-Za-z0-9_]*)", line)
            if m:
                class_name = m.group(1)
            continue
        m = DATACLASS_FIELD.match(line)
        if m and class_name:
            rows.append({
                "param": f"{class_name}.{m.group(1)}",
                "value": m.group(2).split("#")[0].strip(),
                "file": f"素材与源码/{path.relative_to(SRC).as_posix()}",
                "line": i,
                "scope": scope,
            })
            continue
        m = MODULE_CONST.match(line)
        if m:
            rows.append({
                "param": m.group(1),
                "value": m.group(2).split("#")[0].strip(),
                "file": f"素材与源码/{path.relative_to(SRC).as_posix()}",
                "line": i,
                "scope": scope,
            })
    return rows


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="抽取代码里写死的参数")
    ap.add_argument("--out", default=str(OUT))
    ap.add_argument("--grep", help="只显示值里包含该子串的行")
    args = ap.parse_args(argv)

    rows: list[dict] = []
    for rel, scope in TARGETS:
        rows.extend(scan(SRC / rel, scope))

    if args.grep:
        needle = args.grep
        hits = [r for r in rows if needle in r["value"] or needle in r["param"]]
        print(f"{len(hits)} 条命中 “{needle}”：")
        for r in hits:
            print(f"  {r['param']:<38} = {r['value']:<22} {r['file']}:{r['line']}")
        return 0 if hits else 1

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["param", "value", "file", "line", "scope"])
        w.writeheader()
        w.writerows(rows)

    groups: dict[str, int] = {}
    for r in rows:
        groups[r["scope"]] = groups.get(r["scope"], 0) + 1
    print(f"写入 {out}（{len(rows)} 条）")
    for k, v in sorted(groups.items(), key=lambda kv: -kv[1]):
        print(f"  {k:<12} {v:>3} 条")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
