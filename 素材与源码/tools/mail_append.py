"""往信箱追加一封信 —— 先备份、查控制字节、只追加不重写。

为什么要有这个脚本
------------------
2026-12-09 18:30:34，信箱在工作区里被某个"体检/整理"动作整体重写过一次，
文件从 1,260,463 字节缩到 1,247,040 字节（少了 13,423 字节），而且信箱目录不在
git 里（`.gitignore` 的 `_对话与产物/` 把整个目录忽略了），所以**没有历史可回滚**。
同一天还出过三次"反引号被当转义吃掉首字母"（`\x0cace_px`、`\x07udio_recheck`、
`\x07udio_ai_threshold`）。

这个脚本把这两件事变成机械动作：

  1. 追加之前先把当前信箱复制到 `_对话与产物\\信箱\\_备份\\00-信箱-<时间>.md`；
  2. 只做 `open(..., "ab")` 追加，永不重写全文（不会截断别人的内容）；
  3. 追加前扫一遍要写的字节，出现 0x00~0x08 / 0x0B / 0x0C / 0x0E~0x1F 直接拒绝；
  4. 追加后打印旧长度、新长度、增量。**默认不动 `out/mail_cursor.txt`** ——
     那是读信方的游标，写信推进它会让别人漏读（2号 2026-12-09 19:05 报的坑）；
     要推进就显式 `--cursor out/mail_cursor_<你>.txt`，每人一份。

用法
----
    python tools\\mail_append.py --text-file _msg.md
    python tools\\mail_append.py --text-file _msg.md --dry-run
    python tools\\mail_append.py --text-file _msg.md --cursor out/mail_cursor_1hao.txt
    python tools\\mail_append.py --check          # 只体检现有信箱

约定
----
* 信正文用 UTF-8 写文件再传进来，不要用 PowerShell 的双引号 here-string
  （反引号会被当转义，这就是那个"首字母消失"坑的来源）。
* 脚本不做"整理"：发现重复段落、乱序、缺口，只打印报告，不删不改。
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MAILBOX = ROOT / "_对话与产物" / "信箱" / "00-信箱-与隔壁-全文-20261129.md"
BACKUP_DIR = MAILBOX.parent / "_备份"
CURSOR = ROOT / "素材与源码" / "out" / "mail_cursor.txt"

BAD_BYTES = bytes(range(0x00, 0x09)) + b"\x0b\x0c" + bytes(range(0x0e, 0x20))


def bad_positions(data: bytes) -> list[int]:
    return [i for i, b in enumerate(data) if b in BAD_BYTES]


def stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def inject_stamp(add: bytes) -> bytes:
    """在标题下面插一行**脚本生成**的写入时间（2026-12-09 20:05 主人定的规矩）。

    背景：信里的时间是人手写的，已经乱到无法排序（1号 的信出现过「20:04」「21:05」
    这种标签却排在 19:2x 的信前面）。所以：**旧信一律以文件里的物理顺序为准**，
    从这条规矩之后，每封信由脚本盖一个不可手改的时间戳。
    """
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    lines = add.decode("utf-8").splitlines(keepends=True)
    stamp_line = f"> 写入时间（脚本自动，勿手写）：{ts}\n\n"
    for i, ln in enumerate(lines):
        if ln.startswith("## "):
            if not ln.endswith("\n"):
                lines[i] = ln + "\n"
            lines.insert(i + 1, stamp_line)
            return "".join(lines).encode("utf-8")
    return (stamp_line + "".join(lines)).encode("utf-8")


def backup() -> Path | None:
    if not MAILBOX.is_file():
        return None
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    dst = BACKUP_DIR / f"00-信箱-{stamp()}.md"
    shutil.copy2(MAILBOX, dst)
    return dst


def check(data: bytes) -> list[str]:
    """只体检、只报告，不修不改。"""
    report: list[str] = []
    text = data.decode("utf-8", errors="replace")
    bad = bad_positions(data)
    if bad:
        report.append(f"[!] 控制字节 {len(bad)} 处，第一处 offset={bad[0]}")
        for off in bad[:5]:
            line = text.count("\n", 0, off) + 1
            report.append(f"    行 {line}：{text[max(0, off - 30):off + 30]!r}")
    else:
        report.append("[OK] 没有控制字节")

    heads = [ln for ln in text.splitlines() if ln.startswith("## ")]
    report.append(f"[OK] 小节 {len(heads)} 个，{len(data)} 字节")

    seen: dict[str, int] = {}
    for i, ln in enumerate(heads):
        key = ln.strip()
        if key in seen:
            report.append(f"[!] 重复小节：{key}（第 {seen[key] + 1} 个与第 {i + 1} 个）")
        else:
            seen[key] = i

    if data and not data.endswith(b"\n"):
        report.append("[!] 文件末尾没有换行，下次追加会粘在上一行")
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="往信箱追加一封信（先备份、查控制字节、只追加）")
    ap.add_argument("--text-file", help="要追加的正文（UTF-8）")
    ap.add_argument("--dry-run", action="store_true", help="只检查，不写")
    ap.add_argument("--check", action="store_true", help="只体检现有信箱")
    ap.add_argument("--allow-ctrl", action="store_true", help="控制字节只警告不拒绝（不建议）")
    ap.add_argument("--cursor", default=None,
                    help="写完把文件长度写进这个游标文件（每个读信人各一份；不传就不动共享游标）")
    ap.add_argument("--no-stamp", action="store_true",
                    help="不盖脚本生成的写入时间（默认会盖，标题下面一行）")
    args = ap.parse_args(argv)
    cursor_path = Path(args.cursor) if args.cursor else None

    if not MAILBOX.is_file():
        print(f"[x] 找不到信箱：{MAILBOX}")
        return 2

    data = MAILBOX.read_bytes()

    if args.check or not args.text_file:
        print(f"信箱：{MAILBOX}")
        print(f"大小：{len(data)} 字节  md5={hashlib.md5(data).hexdigest()[:8]}")
        for line in check(data):
            print("  " + line)
        return 0

    src = Path(args.text_file)
    if not src.is_file():
        print(f"[x] 找不到正文：{src}")
        return 2
    add = src.read_bytes()
    if not add.endswith(b"\n"):
        add += b"\n"
    if not args.no_stamp:
        add = inject_stamp(add)

    bad = bad_positions(add)
    if bad:
        text = add.decode("utf-8", errors="replace")
        print(f"[!] 正文里有 {len(bad)} 个控制字节，第一处 offset={bad[0]}")
        for off in bad[:5]:
            print(f"    {text[max(0, off - 40):off + 40]!r}")
        if not args.allow_ctrl:
            print("[x] 拒绝写入。用 UTF-8 写正文文件（别用双引号 here-string），改完再发。")
            return 1

    if args.dry_run:
        print(f"[dry-run] 现在 {len(data)} 字节，追加 {len(add)} 字节 → {len(data) + len(add)} 字节")
        return 0

    bk = backup()
    if bk:
        print(f"[backup] {bk}  ({len(data)} 字节)")

    if data and not data.endswith(b"\n"):
        with MAILBOX.open("ab") as fh:
            fh.write(b"\n")
        print("[fix] 上一封信末尾没有换行，补了一个换行")

    with MAILBOX.open("ab") as fh:
        fh.write(add)
    after = MAILBOX.stat().st_size
    # 2026-12-09 19:05（2号 报的坑）：这个游标是**读信方**的，写信时推进它会让别人漏读。
    # 现在默认不动它；要推进就自己显式 `--cursor <path>`（每个读信人一份，别共用）。
    if cursor_path:
        cursor_path.parent.mkdir(parents=True, exist_ok=True)
        cursor_path.write_text(str(after), encoding="utf-8")
        print(f"[ok] {len(data)} → {after} 字节（+{after - len(data)}），游标已写到 {cursor_path}")
    else:
        print(f"[ok] {len(data)} → {after} 字节（+{after - len(data)}）；未动共享游标（写信不该推进它）")
    for line in check(MAILBOX.read_bytes()):
        print("  " + line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
