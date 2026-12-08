#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""scan_encoding.py —— 写文件之后的编码体检（控制字符 / 替换符 / 反斜杠吃字）

背景
----
这台机器上同一个坑已经咬过四次：字符串里写路径，反斜杠被当成转义序列解析，
于是文件名首字母被吃掉——`frame.css` 变成「换页符 + rame.css」、
`not_supported` 的 n 变成换行、`analyze()` 的 a 变成响铃。
表现是"文件看着少了个字母"，非常难查。

这个工具只做三件事，不猜、不改文件：
  1. FAIL  控制字符：[\x00-\x08\x0b\x0c\x0e-\x1f]
  2. FAIL  U+FFFD（编码替换符）与四种常见乱码串（字面量用 \\u 转义写，避免工具扫自己）
  3. WARN  反斜杠 + 单词 + 已知扩展名（文件名首字母被吃掉的现场）

用法
----
    python scan_encoding.py <文件或目录> [更多路径...]
    python scan_encoding.py _对话与产物\信箱 --ext .md
    python scan_encoding.py . --json            # 机器可读，便于挂 CI
    python scan_encoding.py . --quiet           # 只输出结论行

    --ext .md,.txt     只看这些扩展名（默认: .md .txt .json .py .js .html .css .bat .ps1 .yaml .yml）
    --max-mb 50        单个文件超过这个大小跳过（默认 50）
    --fail-on warn     把 WARN 也算失败（默认只有 FAIL 返回非零）
    --json             输出 JSON 报告

退出码
------
    0  干净（或只有 WARN 且没加 --fail-on warn）
    1  发现 FAIL（或 --fail-on warn 时发现 WARN）
    2  参数错误 / 路径不存在
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass, field
from typing import Iterable

# ── 检测规则 ────────────────────────────────────────────────────────────

CTRL_CHARS = {c for c in range(0x20) if c not in (0x09, 0x0A, 0x0D)}   # 保留 \t \n \r
CTRL_NAMES = {
    0x00: "NUL", 0x01: "SOH", 0x02: "STX", 0x03: "ETX", 0x04: "EOT", 0x05: "ENQ",
    0x06: "ACK", 0x07: "BEL", 0x08: "BS", 0x0B: "VT", 0x0C: "FF", 0x0E: "SO",
    0x0F: "SI", 0x10: "DLE", 0x11: "DC1", 0x12: "DC2", 0x13: "DC3", 0x14: "DC4",
    0x15: "NAK", 0x16: "SYN", 0x17: "ETB", 0x18: "CAN", 0x19: "EM", 0x1A: "SUB",
    0x1B: "ESC", 0x1C: "FS", 0x1D: "GS", 0x1E: "RS", 0x1F: "US",
}

MOJIBAKE = (
    "\u951f\u65a4\u62f7",  # GBK 把 UTF-8 解坏时最常见的三字组合
    "\u00ef\u00bf\u00bd",  # UTF-8 替换符被当 Latin-1 解出的三字节
    "\u00e2\u20ac",        # UTF-8 引号/破折号被当 Latin-1 解
    "\u00c3\u00a9",        # é 被二次编码
)

# 文件名首字母被吃掉的样子：反斜杠 + 单词 + 扩展名。
# 只在"反斜杠前面不是路径字符"时才可疑——`鉴真基线测试\tools\baseline_run.py`
# 里的第二段反斜杠前面是 `s`，属于正常路径分隔，不能报。
EATEN_RE = re.compile(
    r"(?<![\w\\/:.\-])"
    r"\\[A-Za-z][\w\-]*\.(?:css|js|mjs|html|htm|py|md|txt|json|ya?ml|bat|ps1|onnx|mp4|wav|png|jpg|ico|exe)\b"
)

DEFAULT_EXTS = {
    ".md", ".txt", ".json", ".jsonl", ".py", ".js", ".mjs", ".html", ".css",
    ".bat", ".cmd", ".ps1", ".yaml", ".yml", ".csv", ".ini",
}

SKIP_DIRS = {
    ".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build",
    "out", ".dsh-pilot", ".idea", ".vscode",
}


@dataclass
class Finding:
    level: str          # FAIL | WARN
    kind: str           # ctrl | fffd | mojibake | eaten
    path: str
    line: int
    column: int
    detail: str

    def as_dict(self) -> dict:
        return {
            "level": self.level, "kind": self.kind, "path": self.path,
            "line": self.line, "column": self.column, "detail": self.detail,
        }


@dataclass
class Report:
    scanned: int = 0
    skipped: int = 0
    findings: list[Finding] = field(default_factory=list)

    def add(self, f: Finding) -> None:
        self.findings.append(f)

    @property
    def fails(self) -> list[Finding]:
        return [f for f in self.findings if f.level == "FAIL"]

    @property
    def warns(self) -> list[Finding]:
        return [f for f in self.findings if f.level == "WARN"]


# ── 单个文件 ────────────────────────────────────────────────────────────

def scan_bytes(raw: bytes, path: str) -> list[Finding]:
    """按字节找控制字符，再按文本找替换符与吃字。

    带 BOM 的 UTF-16/UTF-8 文件要先按 BOM 解码：UTF-16 的每个 ASCII 字符后跟一个
    NUL 字节，若按 UTF-8 逐字节扫，会把整篇正文误报成控制字符。
    """
    out: list[Finding] = []

    # 0) BOM 判定：UTF-16 走解码后扫，其余按字节扫
    encoding = None
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        encoding = "utf-16"
    elif raw.startswith(b"\xef\xbb\xbf"):
        encoding = "utf-8-sig"

    # 1) 控制字符：逐字节定位（不依赖解码是否成功）
    if encoding is None:
        line, col = 1, 1
        for i, b in enumerate(raw):
            if b == 0x0A:
                line, col = line + 1, 1
                continue
            if b in CTRL_CHARS:
                name = CTRL_NAMES.get(b, f"0x{b:02x}")
                ctx = raw[max(0, i - 24): i + 24].decode("utf-8", "replace")
                ctx = ctx.replace("\n", "\\n").replace("\r", "\\r")
                out.append(Finding("FAIL", "ctrl", path, line, col,
                                   f"{name}(0x{b:02x}) 偏移 {i}  上下文: {ctx!r}"))
            col += 1

    # 2) 文本层：替换符 / 乱码串 / 吃字
    try:
        text = raw.decode(encoding or "utf-8")
    except UnicodeDecodeError as e:
        if encoding is None:
            out.append(Finding("FAIL", "decode", path, 0, 0,
                               f"不是合法 UTF-8：{e}（可能被 GBK 写过）"))
        text = raw.decode(encoding or "utf-8", "replace")

    for m in re.finditer("\ufffd", text):
        ln, cl = _pos(text, m.start())
        out.append(Finding("FAIL", "fffd", path, ln, cl, "U+FFFD 编码替换符"))

    for bad in MOJIBAKE:
        start = 0
        while True:
            i = text.find(bad, start)
            if i < 0:
                break
            ln, cl = _pos(text, i)
            out.append(Finding("FAIL", "mojibake", path, ln, cl, f"疑似乱码串 {bad!r}"))
            start = i + len(bad)

    for m in EATEN_RE.finditer(text):
        ln, cl = _pos(text, m.start())
        out.append(Finding("WARN", "eaten", path, ln, cl,
                           f"反斜杠 + 单词 + 扩展名 {m.group(0)!r}："
                           f"如果本意是路径分隔符，这里已被转义吃掉"))

    return out


def _pos(text: str, idx: int) -> tuple[int, int]:
    line = text.count("\n", 0, idx) + 1
    last = text.rfind("\n", 0, idx)
    return line, idx - last


# ── 遍历 ────────────────────────────────────────────────────────────────

def iter_files(paths: Iterable[str], exts: set[str]):
    for p in paths:
        if os.path.isfile(p):
            yield p
            continue
        for root, dirs, files in os.walk(p):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for name in files:
                if os.path.splitext(name)[1].lower() in exts:
                    yield os.path.join(root, name)


def run(paths: list[str], exts: set[str], max_mb: float, report: Report) -> None:
    for path in iter_files(paths, exts):
        try:
            size = os.path.getsize(path)
        except OSError:
            report.skipped += 1
            continue
        if size > max_mb * 1024 * 1024:
            report.skipped += 1
            continue
        try:
            raw = open(path, "rb").read()
        except OSError:
            report.skipped += 1
            continue
        report.scanned += 1
        for f in scan_bytes(raw, path):
            report.add(f)


# ── 输出 ────────────────────────────────────────────────────────────────

def _p(text: str) -> None:
    """按控制台编码安全打印。

    Windows 控制台常见 GBK（cp936），里面没有 ✘ / ✔ / … 这些符号，直接 print
    会抛 UnicodeEncodeError 把整次扫描打断——2026-12-08 19:20 就踩过一次。
    """
    enc = (sys.stdout.encoding or "utf-8")
    try:
        print(text)
    except UnicodeEncodeError:
        print(text.encode(enc, "replace").decode(enc, "replace"))


def print_human(report: Report, quiet: bool, per_file: int = 8) -> None:
    """按文件分组输出。一个文件命中几百处时不刷屏，只列前 per_file 条。"""
    by_path: dict[str, list[Finding]] = {}
    for f in report.findings:
        if quiet and f.level != "FAIL":
            continue
        by_path.setdefault(f.path, []).append(f)

    for path in sorted(by_path, key=lambda p: (-len(by_path[p]), p)):
        items = by_path[path]
        fails = sum(1 for f in items if f.level == "FAIL")
        warns = len(items) - fails
        _p(f"\n{path}  （FAIL {fails}，WARN {warns}）")
        for f in items[:per_file]:
            loc = f":{f.line}:{f.column}" if f.line else ""
            mark = "✘" if f.level == "FAIL" else "!"
            _p(f"  {mark} {loc}  {f.detail}")
        if len(items) > per_file:
            _p(f"  … 还有 {len(items) - per_file} 处（看全量加 --json）")

    _p('')
    _p(f"扫描 {report.scanned} 个文件，跳过 {report.skipped} 个；"
          f"FAIL {len(report.fails)}，WARN {len(report.warns)}")
    if not report.fails:
        print("结论：没有控制字符、没有编码替换符。" +
              ("（WARN 请人工看一眼，路径本来就带反斜杠的可忽略）" if report.warns else ""))


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(
        description="写完文件之后检查：控制字符 / U+FFFD / 反斜杠吃字",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="*", default=["."], help="文件或目录（默认当前目录）")
    ap.add_argument("--ext", default=None,
                    help="只看这些扩展名，逗号分隔（默认一票文本格式）")
    ap.add_argument("--max-mb", type=float, default=50.0, help="单文件大小上限（MB）")
    ap.add_argument("--fail-on", choices=("fail", "warn"), default="fail",
                    help="什么级别算失败（默认 fail）")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    ap.add_argument("--quiet", action="store_true", help="只输出 FAIL 与结论行")
    args = ap.parse_args(argv)

    ext_list = DEFAULT_EXTS if not args.ext else {
        e if e.startswith(".") else "." + e
        for e in (x.strip().lower() for x in args.ext.split(",") if x.strip())
    }

    missing = [p for p in args.paths if not os.path.exists(p)]
    if missing:
        for p in missing:
            print(f"路径不存在: {p}", file=sys.stderr)
        return 2

    report = Report()
    run(args.paths, ext_list, args.max_mb, report)

    if args.json:
        print(json.dumps({
            "scanned": report.scanned,
            "skipped": report.skipped,
            "fail": len(report.fails),
            "warn": len(report.warns),
            "findings": [f.as_dict() for f in report.findings],
        }, ensure_ascii=False, indent=2))
    else:
        print_human(report, args.quiet)

    if report.fails:
        return 1
    if args.fail_on == "warn" and report.warns:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
