# -*- coding: utf-8 -*-
"""信箱体检：控制字符（\\x0c / \\x07 / 单独 \\r）与未闭合代码块。

c:\u8fd9\u4e2a\u4ed3\u5e93\u91cc\u5df2\u7ecf\u51fa\u73b0\u8fc7\u4e09\u6b21\u201c\u5199\u5165\u8def\u5f84\u628a\\f \\r \\x07 \u5f53\u8f6c\u4e49\u201d\u7684\u4e8b\u6545\uff08`\\x0cace_fps`\u3001`\\neason`\u3001`\\x07udio_recheck`\uff09\u3002
\u8fd9\u4e2a\u811a\u672c\u53ea\u8bfb\u4e0d\u5199\uff0c\u7ed9\u51fa\u884c\u53f7\u4e0e\u4e0a\u4e0b\u6587\uff0c\u65b9\u4fbf\u4e00\u773c\u770b\u51fa\u54ea\u4e2a\u5b57\u88ab\u5403\u4e86\u3002

\u7528\u6cd5\uff1apython tools\\check_mailbox.py [path]
"""
import pathlib
import sys

DEFAULT = pathlib.Path(
    r"D:\设置\项目\AI Synthetic Audio-Visual Dual-Mode Authenticity Verification System"
    r"\_对话与产物\信箱\00-信箱-与隔壁-全文-20261129.md"
)

ALLOWED = {"\r", "\n", "\t"}


def main(path=DEFAULT):
    raw = path.read_bytes()
    text = raw.decode("utf-8", errors="replace")
    lines = text.split("\n")

    print(f"文件 {len(raw):,} 字节 / {len(lines):,} 行（按 \\n 切）")
    problems = 0

    # 1) 控制字符
    for no, line in enumerate(lines, 1):
        bad = [(i, c) for i, c in enumerate(line) if c < " " and c not in ALLOWED]
        if bad:
            for i, c in bad:
                ctx = line[max(0, i - 30):i + 20]
                print(f"[ctl] 行 {no} U+{ord(c):04X} …{ctx}…")
                problems += 1

    # 2) 单独 \r（\r 后面不是 \n）—— 这就是 "reason" 少一个 r 的现场
    #    注意按 \n 切行后，CRLF 会在行尾留一个 \r，那是正常的，先去掉再查。
    for no, line in enumerate(lines, 1):
        body = line[:-1] if line.endswith("\r") else line
        if "\r" in body:
            i = body.index("\r")
            print(f"[cr ] 行 {no} 行内出现 \\r …{body[max(0, i - 30):i + 20]}…")
            problems += 1

    # 3) 未闭合代码块（按行数奇偶粗判；每行开头 ``` 计一个围栏）
    fences = [no for no, line in enumerate(lines, 1) if line.lstrip().startswith("```")]
    if len(fences) % 2:
        print(f"[fence] 围栏 {len(fences)} 个（奇数）—— 最后一个是行 {fences[-1]}，可能没闭合")
        problems += 1

    # 4) BOM
    if raw.startswith(b"\xef\xbb\xbf"):
        print("[bom] 文件以 BOM 开头")
        problems += 1

    print(f"\n合计问题 {problems} 处" if problems else "\n没有发现问题")
    return 1 if problems else 0


if __name__ == "__main__":
    target = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT
    raise SystemExit(main(target))
