#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""DualGuard 环境自检：告诉新手「到底缺什么、缺了会怎样、怎么补」。

    python check_env.py            # 人或 CI 看
    python check_env.py --json     # 机器读

退出码：0 = 没有致命缺失（可能仍有警告）；1 = 有 FAIL。

放在仓库根、纯 ASCII 文件名，是为了让 `01-环境自检.bat` 能用 `%~dp0check_env.py`
调用 —— .bat 里一旦出现中文路径字面量，控制台码页（936/65001）不同就会读错路径。

设计原则：只说真话。没有模型就直说「只能跑演示模式」，不写「已就绪」。
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parent
def _suite_dirs() -> tuple[str, ...]:
    """上游套件目录名。

    2026-12-11（2号 报 P3-1）：原来是 `("鉴真模型", "鉴真模型")` 两个同名项，
    等于只查一个目录、体检表里还会把同一套打印两遍。这里保留默认名，再把根目录
    下**看起来像套件**的目录（名字含「鉴真」或「模型」、且真能找到权重）补进来，
    解压成带版本后缀的目录时也能认。
    """
    names = ["鉴真模型"]
    try:
        children = sorted(p for p in WORKSPACE.iterdir() if p.is_dir())
    except OSError:
        return tuple(names)
    for child in children:
        if child.name in names or not ("鉴真" in child.name or "模型" in child.name):
            continue
        has_gend = next(iter(child.rglob("gend.onnx")), None) is not None
        has_voice = next((p for p in child.rglob("model.onnx")
                          if "voice" in str(p).lower()), None) is not None
        if has_gend or has_voice:
            names.append(child.name)
    return tuple(names)


SUITE_DIRS = _suite_dirs()
RESULTS: list[dict] = []


def _find_src() -> Path | None:
    """定位源码目录：优先找含 server/api/main.py 的子目录，避免依赖中文名。"""
    for cand in (WORKSPACE / "程序", WORKSPACE / "src"):
        if (cand / "server" / "api" / "main.py").is_file():
            return cand
    for child in WORKSPACE.iterdir():
        if child.is_dir() and (child / "server" / "api" / "main.py").is_file():
            return child
    return None


SRC = _find_src()


def _configure_stdout() -> None:
    """按控制台实际码页转码，避免 GBK 控制台打不出中文。

    不看 isatty：被 cmd 管道接走时同样按控制台码页转，否则 PowerShell / 日志里是乱码。
    真需要 UTF-8 文件输出就设 PYTHONIOENCODING=utf-8，这里不覆盖已有的显式设置。
    """
    if "PYTHONIOENCODING" in os.environ:
        return
    enc = "utf-8"
    try:
        import ctypes
        cp = ctypes.windll.kernel32.GetConsoleOutputCP()
        enc = {936: "gbk", 950: "big5", 65001: "utf-8"}.get(cp, "utf-8")
    except Exception:
        pass
    try:
        sys.stdout.reconfigure(encoding=enc, errors="replace")
        sys.stderr.reconfigure(encoding=enc, errors="replace")
    except Exception:
        pass


def add(level: str, item: str, detail: str, fix: str = "") -> None:
    RESULTS.append({"level": level, "item": item, "detail": detail, "fix": fix})


def port_open(port: int, timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def human(n: float) -> str:
    for unit in ("B", "KB", "MB"):
        if n < 1024:
            return f"{n:.1f}{unit}"
        n /= 1024.0
    return f"{n:.1f}GB"


def dir_size(path: Path) -> int:
    total = 0
    for p in path.rglob("*"):
        try:
            if p.is_file():
                total += p.stat().st_size
        except OSError:
            pass
    return total


def check_layout() -> None:
    if SRC is None:
        add("FAIL", "源码目录", "找不到含 server/api/main.py 的目录",
            "确认解压完整；源码目录应含 client/ server/ shared/ configs/ tools/")
    else:
        add("OK", "源码目录", SRC.name)


def check_python() -> None:
    v = sys.version_info
    if v < (3, 9):
        add("FAIL", "Python 版本", f"{v.major}.{v.minor}，需要 ≥ 3.9",
            "装 Python 3.10/3.11（推荐 conda 环境 shenying）")
    else:
        add("OK", "Python 版本", f"{v.major}.{v.minor}.{v.micro}  ({sys.executable})")


def check_deps() -> None:
    missing = []
    for mod in ("fastapi", "uvicorn", "yaml", "numpy", "cv2"):
        try:
            __import__(mod)
        except ImportError:
            missing.append(mod)
    if missing:
        hint = "pip install -r requirements-server.txt"
        if "envs" not in sys.executable.lower():
            hint = ("当前解释器不是 conda 环境（看起来是系统 Python）。先激活 shenying："
                    "conda activate shenying，或双击 01-环境自检.bat 让它自己挑解释器。"
                    "确实要在本环境装就 " + hint)
        add("FAIL", "服务端依赖", "缺 " + ", ".join(missing), hint)
    else:
        add("OK", "服务端依赖", "fastapi / uvicorn / yaml / numpy / cv2 都在")


def _get_json(url: str, timeout: float = 1.5) -> dict:
    """读一个 JSON 端点（单独拿出来是为了自测能打桩，不用真起服务）。"""
    import urllib.request                                    # noqa: PLC0415

    with urllib.request.urlopen(url, timeout=timeout) as r:  # noqa: S310
        return json.loads(r.read().decode("utf-8", "replace"))


def check_ascii_tmp() -> None:
    """ASCII 临时目录：OpenCV 读 ONNX 只认窄字符路径，这里挑不到就会静默降级成"没脸"。

    判红口径在 `程序/shared/health_judge.py`（与启动器共用一份）：拿不到目录是 **FAIL**，
    不是 Warn —— 第七轮现场就是"体检全绿、功能一直没脸"。
    """
    try:
        sys.path.insert(0, str(WORKSPACE / "程序"))
        from shared.ascii_tmp import ascii_tmpdir, candidates       # noqa: PLC0415
        from shared.health_judge import ascii_verdict              # noqa: PLC0415
    except Exception as e:                                          # noqa: BLE001
        add("WARN", "ASCII 临时目录", f"探测脚本不可用：{e}", "确认 程序\\shared\\ascii_tmp.py 在")
        return
    d = ascii_tmpdir()
    level, why = ascii_verdict(d)
    if level == "fail":
        add("FAIL", "ASCII 临时目录", f"{why}（{len(candidates())} 个候选都没成）",
            "设 DUALGUARD_ASCII_TMP 到一个纯 ASCII 可写目录（如 C:\\dg_tmp）；"
            "否则 YuNet 会降级成 none，界面表现是「一直没脸」")
        return
    add("OK", "ASCII 临时目录", why)


def check_front() -> None:
    """上游人脸检测器与降级项 —— 服务没起时只提示，不算红（否则离线自检全红）。

    现场事故（第七轮 P1-2）：`front_detector` 是 `none` 时 `01-环境自检.bat` 照样
    打「齐了，可以开始」、退出码 0，结果视频轴其实全废。判红规则见 shared/health_judge.py。
    """
    url = (os.environ.get("DUALGUARD_HEALTH_URL") or "http://127.0.0.1:8000/healthz").strip()
    try:
        info = _get_json(url)
    except Exception as e:                                          # noqa: BLE001
        add("INFO", "上游人脸检测器", f"读不到 {url}（{type(e).__name__}），本项跳过",
            "服务起来后重跑一次就能判；这不是缺陷")
        return
    if not isinstance(info, dict) or "front_detector" not in info:
        add("INFO", "上游人脸检测器", f"{url} 没报 front_detector，本项跳过",
            "老版本服务端没有这个字段；升级后重跑")
        return
    try:
        from shared.health_judge import front_verdict              # noqa: PLC0415
    except Exception as e:                                          # noqa: BLE001
        add("WARN", "上游人脸检测器", f"判定脚本不可用：{e}", "确认 程序\\shared\\health_judge.py 在")
        return
    det = info.get("front_detector")
    deg = info.get("degraded")
    level, why = front_verdict(det, deg)
    if level == "fail":
        add("FAIL", "上游人脸检测器", why, "换回 yunet，或看 /healthz 的 degraded 明细")
    elif level == "warn":
        add("WARN", "上游人脸检测器", why, "新检测器要先拿真人/生成样本标定，再进白名单")
    else:
        add("OK", "上游人脸检测器", f"{det}（degraded={deg or []}）")


def check_yunet() -> None:
    if SRC is None:
        return
    p = SRC / "models" / "yunet.onnx"
    if p.is_file() and p.stat().st_size > 100_000:
        add("OK", "YuNet 人脸检测模型", f"{human(p.stat().st_size)}（仓库里自带，只负责找脸，不判真假）")
    else:
        add("FAIL", "YuNet 人脸检测模型", "models/yunet.onnx 缺失或损坏",
            "从 opencv_zoo 下 face_detection_yunet_2023mar.onnx 改名放回去（227KB）")


def check_suite() -> None:
    found = False
    for name in SUITE_DIRS:
        d = WORKSPACE / name
        if not d.is_dir():
            add("WARN", f"{name}/", "不存在",
                "上游鉴真套件，各约 2.4GB，未随仓库分发。没有它 10091 起不来，"
                "只能跑演示模式（假分数）")
            continue
        found = True
        gend = next(iter(d.rglob("gend.onnx")), None)
        voice = next((p for p in d.rglob("model.onnx") if "voice" in str(p).lower()), None)
        if gend:
            add("OK", f"{name}/ 视觉权重", f"{gend.name}  {human(gend.stat().st_size)}")
        else:
            add("WARN", f"{name}/ 视觉权重", "没找到 gend.onnx（1.16GB）", "套件不完整，视频复核不可用")
        if voice:
            add("OK", f"{name}/ 音频权重", f"{voice.name}  {human(voice.stat().st_size)}")
        else:
            add("WARN", f"{name}/ 音频权重", "没找到 voice/model.onnx（1.2GB）", "套件不完整，音频复核不可用")
        add("OK", f"{name}/ 总体积", human(dir_size(d)))
    if not found:
        add("WARN", "运行模式", "只能跑演示模式：分数是哈希假值，界面会标「演示数据」",
            "这不是 bug。要真实分数必须补上游套件，说明见 README §六")


def check_secrets() -> None:
    if SRC is None:
        return
    p = SRC / "secrets.bat"
    if not p.is_file():
        add("WARN", "secrets.bat", "不存在，会用默认 dev-token",
            "复制 secrets.sample.bat 成 secrets.bat 并填真实值；"
            "只用演示模式可以不建，连上游时必须建")
        return
    text = p.read_text(encoding="utf-8", errors="replace")
    if "change-me" in text:
        add("WARN", "secrets.bat", "还是模板占位符 change-me",
            "把 SHENYING_TOKEN / SHENYING_RECHECK_KEY 等改成真实值")
    else:
        add("OK", "secrets.bat", "已配置（内容不打印，避免密钥出现在日志/截图里）")


def _ports_from_backend_bat() -> tuple[int, int]:
    """从 configs\\backend.bat 读端口；读不到就用 v2.1 的默认值。

    为什么不再写死 10091：端口跟后端档案走（v2.0=1009x，v2.1=2009x），
    写死会让换过档案的人看到"上游没起"的假警告。
    """
    svc = WORKSPACE / "程序"
    bat = svc / "configs" / "backend.bat"
    ours, upstream = 8000, 20091
    if bat.is_file():
        try:
            text = bat.read_text(encoding="ascii", errors="ignore")
        except OSError:
            return ours, upstream
        for line in text.splitlines():
            s = line.strip()
            if s.lower().startswith("set ") and "=" in s:
                k, _, v = s[4:].partition("=")
                k = k.strip().strip('"').lower()
                v = v.strip().strip('"')
                if k == "port_face" and v.isdigit():
                    upstream = int(v)
                elif k == "port_ours" and v.isdigit():
                    ours = int(v)
    return ours, upstream


def check_ports() -> None:
    ours, upstream = _ports_from_backend_bat()
    for port, what, how in (
        (ours, "服务端", "双击 02-一键启动.bat（或 03-启动服务.bat）"),
        (upstream, "上游模型", "双击 02-一键启动.bat（会自动拉起）"),
    ):
        if port_open(port):
            add("OK", f"端口 {port}", f"{what}已在监听")
        else:
            add("INFO", f"端口 {port}", f"{what}没起", f"要跑就{how}")


def check_samples() -> None:
    d = WORKSPACE / "鉴真基线测试" / "视频"
    n = len(list(d.rglob("*.mp4"))) if d.is_dir() else 0
    if n:
        add("OK", "基线样本", f"{n} 个 mp4（含真人画面，未随仓库分发）")
    else:
        add("INFO", "基线样本", "没有样本视频",
            "样本是真人脸 + 声音，属生物特征，不公开。复现标定请自己用 "
            "tools/record_take.py 录，或用生成式假样本")


def main() -> int:
    ap = argparse.ArgumentParser(description="DualGuard 环境自检")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args()

    _configure_stdout()
    check_layout()
    check_python()
    check_deps()
    check_yunet()
    check_ascii_tmp()
    check_front()
    check_suite()
    check_secrets()
    check_ports()
    check_samples()

    fails = [r for r in RESULTS if r["level"] == "FAIL"]
    warns = [r for r in RESULTS if r["level"] == "WARN"]

    if args.json:
        print(json.dumps({"ok": not fails, "fail": len(fails), "warn": len(warns),
                          "results": RESULTS}, ensure_ascii=False, indent=2))
        return 0 if not fails else 1

    print("=" * 70)
    print(f"DualGuard 环境自检    {WORKSPACE}")
    print("=" * 70)
    order = {"FAIL": 0, "WARN": 1, "OK": 2, "INFO": 3}
    for r in sorted(RESULTS, key=lambda x: order[x["level"]]):
        print(f"[{r['level']:<4}] {r['item']:<20} {r['detail']}")
        if r["fix"]:
            print(f"         +- {r['fix']}")
    print("-" * 70)
    print(f"结果：{len(fails)} 个致命、{len(warns)} 个警告")
    if fails:
        print("→ 先解决 FAIL，否则跑不起来。")
    elif warns:
        print("→ 能跑，但能力打折；按 WARN 的建议补。")
    else:
        print("→ 齐了，可以开始。")
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main())
