"""产品包收尾清理（2026-12-11 第四轮 P2-1 / P2-6）。

跑在**发布包**里（由 `tools/sync_product.ps1` 用包内 python 调用）：

1. `程序\out\` 只留测试夹具，删掉开发机的历史日志与 pid
   —— 第四轮实测包里带着 `launcher_console.log`（里面是 `D:\\设置\\项目\\...` 这种
   别处路径）、`.svc_host.pid`（上一环境的旧 pid），排障的人会被带偏；
   `smoke_local.py` 也会被旧 `svc_ours.log` 污染。
2. `程序\secrets.bat` 里的 `PY` / `PY_SY` / `PY_RHAI` 是开发机的 conda 绝对路径，
   产品包一律走 `运行环境\\python311`，把这三行注释掉（key 之类保留）。

    python 程序\tools\pack_clean.py            # 直接对所在包生效
    python 程序\tools\pack_clean.py --dry-run  # 只说要删什么
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _out_dir() -> Path:
    cand = ROOT / "out"
    return cand if cand.is_dir() else ROOT.parent / "程序" / "out"


def clean_out(dry: bool) -> int:
    out = _out_dir()
    if not out.is_dir():
        print(f"[skip] 没有 {out}")
        return 0
    junk = []
    for p in out.iterdir():
        if not p.is_file():
            continue
        n = p.name.lower()
        if (p.suffix.lower() in (".log", ".pid") or n == "tap.jpg"
                or n.startswith("launcher_") or n.startswith("roi_case_")):
            junk.append(p)
    if not junk:
        print("[ok] 程序\\out 没有历史日志")
        return 0
    for p in junk:
        if dry:
            print(f"[dry] 会删 {p.name} ({p.stat().st_size} B)")
        else:
            try:
                p.unlink()
            except OSError as e:
                print(f"[WARN] 删不掉 {p.name}: {e}")
    if not dry:
        print(f"[收尾] 清掉 程序\\out 的 {len(junk)} 个历史日志/pid")
    return len(junk)


def _read_bat(p: Path) -> tuple[str, str]:
    raw = p.read_bytes()
    for enc in ("gbk", "utf-8-sig", "utf-8"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1"), "latin-1"


def clean_secrets(dry: bool) -> int:
    p = ROOT / "secrets.bat"
    if not p.is_file():
        print(f"[skip] 没有 {p}")
        return 0
    text, enc = _read_bat(p)
    keep = []
    hit = 0
    for line in text.splitlines(keepends=True):
        s = line.strip().lower()
        if s.startswith("set ") and any(k in s for k in ('"py=', '"py_sy=', '"py_rhai=')):
            hit += 1
            nl = "\r\n" if line.endswith("\r\n") else "\n"
            keep.append("rem [pack] 这一行是开发机 python 路径，打包时已丢弃，请用 运行环境\\python311" + nl)
        else:
            keep.append(line)
    if not hit:
        print("[ok] secrets.bat 没有开发机 python 路径")
        return 0
    if dry:
        print(f"[dry] secrets.bat 有 {hit} 行开发机 python 路径会注释掉")
        return hit
    p.write_bytes("".join(keep).encode(enc, errors="replace"))
    print(f"[收尾] secrets.bat 注释掉 {hit} 行开发机 python 路径（产品包用 运行环境\\python311）")
    return hit


def main() -> int:
    ap = argparse.ArgumentParser(description="产品包收尾清理")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    clean_out(args.dry_run)
    clean_secrets(args.dry_run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
