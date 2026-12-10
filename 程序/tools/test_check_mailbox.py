# -*- coding: utf-8 -*-
"""tools/check_mailbox.py 的自测：造几种坏文件，确认能抓出来；再造好文件，确认不误报。"""
import importlib.util
import pathlib
import tempfile

HERE = pathlib.Path(__file__).resolve()
spec = importlib.util.spec_from_file_location("cm", HERE.with_name("check_mailbox.py"))
cm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cm)

OK = [0]


def case(name, cond, detail=""):
    if cond:
        OK[0] += 1
        print(f"  [PASS] {name}" + (f"  {detail}" if detail else ""))
    else:
        print(f"  [FAIL] {name}  {detail}")
        raise SystemExit(1)


def run(text_bytes):
    import os
    fd, name = tempfile.mkstemp(suffix=".md")
    os.close(fd)                       # Windows：不关 fd，unlink 会 PermissionError
    tmp = pathlib.Path(name)
    tmp.write_bytes(text_bytes)
    try:
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cm.main(tmp)
        return rc, buf.getvalue()
    finally:
        tmp.unlink()


print("一、干净文件")
rc, out = run("# 标题\r\n\r\n正文，`face_fps` 正常。\r\n".encode("utf-8"))
case("干净 CRLF 文件 rc=0", rc == 0, out.strip().splitlines()[-1])

print("二、控制字符")
rc, out = run("正常\r\n\x0cace_fps 被吃了首字母\r\n".encode("utf-8"))
case("抓到 \\x0c", rc == 1 and "U+000C" in out, out.strip().splitlines()[1])

print("三、行内裸 CR")
rc, out = run("和 \reason 连续 3 行\r\n".encode("utf-8"))
case("抓到行内 \\r", rc == 1 and "[cr ]" in out, out.strip().splitlines()[1])

print("四、CRLF 行尾不算问题")
rc, out = run("第一行\r\n第二行\r\n第三行\r\n".encode("utf-8"))
case("CRLF 行尾不误报", rc == 0 and "[cr ]" not in out, out.strip().splitlines()[-1])

print("五、围栏奇偶")
rc, out = run("```\r\n代码\r\n写了一半\r\n".encode("utf-8"))
case("未闭合围栏报出来", rc == 1 and "[fence]" in out, out.strip().splitlines()[1])

print("六、BOM")
rc, out = run(b"\xef\xbb\xbf" + "# 标题\r\n".encode("utf-8"))
case("BOM 报出来", rc == 1 and "[bom]" in out, out.strip().splitlines()[1])

print(f"\n合计 {OK[0]} 项全通过")
