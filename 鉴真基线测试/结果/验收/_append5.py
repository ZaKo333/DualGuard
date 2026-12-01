# -*- coding: utf-8 -*-
"""把 _add5.md 追加到信箱末尾。"""
import pathlib

mb = pathlib.Path(r"D:\设置\项目\AI Synthetic Audio-Visual Dual-Mode Authenticity Verification System\_内部归档\信箱\00-信箱-与隔壁-全文-20261129.md")
add_p = pathlib.Path(r"D:\设置\项目\AI Synthetic Audio-Visual Dual-Mode Authenticity Verification System\鉴真基线测试\结果\验收\_add5.md")

txt = mb.read_text(encoding="utf-8").replace("\r\n", "\n")
add = add_p.read_text(encoding="utf-8").replace("\r\n", "\n")
marker = "## 回复 · 2026-12-01 20:30"
if marker in txt:
    print("已存在，跳过")
else:
    txt = txt if txt.endswith("\n") else txt + "\n"
    txt = txt + add if add.startswith("\n") else txt + "\n" + add
    mb.write_text(txt, encoding="utf-8", newline="\n")
    print("已追加")

d = mb.read_bytes()
s = d.decode("utf-8")
print("字节", len(d), "行", s.count("\n"), "NUL", s.count("\x00"), "FFFD", s.count("\ufffd"))
print("末标题:", [l for l in s.split("\n") if l.startswith("## ")][-1])
