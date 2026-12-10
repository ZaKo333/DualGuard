"""把 DSH 会话记录（session.v4.jsonl[.zstd]）导出成可读的 Markdown 对话记录。

为什么不用现成看板：
    会话存档是 zstd 压缩的 JSONL，里面混着 turn/step、job、delivery 等几十种事件。
    要"看对话"只需要三类：用户说了什么、我答了什么、调了哪些工具。
    其余事件留在原始文件里，不往 Markdown 里灌。

用法：
    python tools\\export_session.py                     # 自动取当前工作区最新的会话
    python tools\\export_session.py --src <文件>         # 指定 jsonl / jsonl.zstd
    python tools\\export_session.py --max-tool-chars 800 # 工具结果截断长度（0=不截断）
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

SESSIONS = Path.home() / ".dsh" / "sessions"
ZSTD = Path(r"E:\WORK\anaconda3\Library\bin\zstd.exe")


def newest_session() -> Path:
    if not SESSIONS.is_dir():
        raise SystemExit(f"找不到会话目录：{SESSIONS}")
    files = [p for p in SESSIONS.rglob("session.v4.jsonl.zstd") if p.is_file()]
    files += [p for p in SESSIONS.rglob("session.v4.jsonl") if p.is_file()]
    if not files:
        raise SystemExit("会话目录里没有 session.v4.jsonl*")
    return max(files, key=lambda p: p.stat().st_mtime)


def to_jsonl(src: Path) -> Path:
    """zstd 就地解到临时目录；已经是 jsonl 就原样返回。"""
    if src.suffix != ".zstd":
        return src
    if not ZSTD.is_file():
        raise SystemExit(f"没找到 zstd：{ZSTD}")
    dst = Path(tempfile.gettempdir()) / (src.stem + ".jsonl")
    subprocess.run([str(ZSTD), "-d", "-f", "-q", str(src), "-o", str(dst)], check=True)
    return dst


def clip(text: str, limit: int) -> str:
    text = text.rstrip()
    if limit and len(text) > limit:
        return text[:limit].rstrip() + f"\n\n…（已截断，原长 {len(text)} 字符）"
    return text


def fmt_time(ms: float | int | None) -> str:
    if not ms:
        return "--:--"
    return datetime.fromtimestamp(ms / 1000).strftime("%H:%M:%S")


def render(jsonl: Path, out: Path, max_tool: int) -> dict:
    stats = {"user": 0, "assistant": 0, "tool": 0, "skipped": 0}
    lines: list[str] = []
    calls: dict[str, tuple[str, str]] = {}   # callId -> (name, args)

    meta: dict = {}
    with jsonl.open(encoding="utf-8") as f:
        for raw in f:
            try:
                ev = json.loads(raw)
            except Exception:
                stats["skipped"] += 1
                continue
            typ = ev.get("type")
            data = ev.get("data") or {}
            stamp = fmt_time(ev.get("time"))

            if typ == "session":
                meta = {
                    "id": ev.get("id", ""),
                    "cwd": ev.get("cwd", ""),
                    "created": ev.get("createdAt", 0),
                    "preset": ev.get("agentPreset", ""),
                }
                continue

            if typ == "user/message":
                texts = [c.get("text", "") for c in data.get("content", []) if c.get("type") == "text"]
                body = "\n\n".join(t for t in texts if t.strip())
                if not body:
                    continue
                stats["user"] += 1
                lines.append(f"\n### 🧑 用户 · {stamp}\n\n{body}\n")
                continue

            if typ == "assistant/message":
                msg = data.get("message") or {}
                texts, tcalls = [], []
                for c in msg.get("content", []):
                    if c.get("type") == "text" and c.get("text", "").strip():
                        texts.append(c["text"].strip())
                    elif c.get("type") == "tool-call":
                        tcalls.append((c.get("id", ""), c.get("name", ""), c.get("arguments", "")))
                if texts:
                    stats["assistant"] += 1
                    lines.append(f"\n### 🤖 助手 · {stamp}\n\n" + "\n\n".join(texts) + "\n")
                for cid, name, args in tcalls:
                    calls[cid] = (name, args)
                    stats["tool"] += 1
                    nice = args if len(args) <= 300 else args[:300] + " …"
                    lines.append(f"\n<sub>🔧 `{name}` {nice}</sub>\n")
                continue

            if typ == "tool/result":
                cid = data.get("toolCallId") or (data.get("message") or {}).get("toolCallId")
                msg = data.get("message") or {}
                parts = [c.get("text", "") for c in msg.get("content", []) if c.get("type") == "text"]
                body = "\n".join(p for p in parts if p.strip())
                if not body:
                    continue
                name = calls.get(cid, ("?", ""))[0]
                flag = "（失败）" if msg.get("isError") else ""
                lines.append(
                    f"\n<details><summary>📤 结果 · {name}{flag} · {len(body)} 字符</summary>\n\n"
                    f"```text\n{clip(body, max_tool)}\n```\n\n</details>\n"
                )
                continue

            stats["skipped"] += 1

    created = datetime.fromtimestamp((meta.get("created") or 0) / 1000).strftime("%Y-%m-%d %H:%M")
    head = [
        "# 对话记录 · 声影鉴真 v2",
        "",
        f"- 会话：`{meta.get('id', '')}`",
        f"- 工作区：`{meta.get('cwd', '')}`",
        f"- 开始时间：{created}",
        f"- 智能体预设：{meta.get('preset', '')}",
        f"- 导出时间：{datetime.now():%Y-%m-%d %H:%M}",
        f"- 统计：用户 {stats['user']} 条 · 助手 {stats['assistant']} 条 · 工具调用 {stats['tool']} 次",
        "",
        "> 工具返回结果默认折叠并截断，展开可见；完整原始记录见会话存档目录。",
        "",
        "---",
    ]
    out.write_text("\n".join(head) + "\n" + "".join(lines), encoding="utf-8")
    return stats


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default="", help="会话文件；默认取最新")
    ap.add_argument("--out", default="", help="输出 md；默认 对话存档/ 下按日期命名")
    ap.add_argument("--max-tool-chars", type=int, default=500, help="工具结果最大字符数，0=不截断")
    args = ap.parse_args()

    src = Path(args.src) if args.src else newest_session()
    jsonl = to_jsonl(src)

    root = Path(__file__).resolve().parent.parent
    out = Path(args.out) if args.out else root.parent / "对话存档" / f"对话记录-{datetime.now():%Y%m%d}.md"
    out.parent.mkdir(parents=True, exist_ok=True)

    stats = render(jsonl, out, args.max_tool_chars)
    size = out.stat().st_size / 1024
    print(f"源：{src}")
    print(f"出：{out}  ({size:,.0f} KB)")
    print(f"用户 {stats['user']} · 助手 {stats['assistant']} · 工具 {stats['tool']} · 跳过 {stats['skipped']} 条内部事件")

    # 顺手把原始会话一起留档，便于将来复核（zstd 原文件，几十 MB 以内）
    raw_dst = out.parent / "原始会话" / src.name
    try:
        raw_dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, raw_dst)
        print(f"原始：{raw_dst}")
    except Exception as exc:
        print(f"原始会话复制失败（不影响导出）：{exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
