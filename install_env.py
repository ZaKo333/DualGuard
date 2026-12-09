#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""DualGuard 环境安装 / 校验脚本。

设计约束：
  1. .bat 里不能写中文路径字面量（cmd 按 OEM 码页解析字节，中文会被截断成 DIR_MISS），
     所以 安装环境.bat 只做"找 conda + 建环境 + 调本脚本"，所有中文路径交给 Python。
  2. 本脚本幂等：重复跑只会补缺，不会重装已满足的包。
  3. 只装依赖、只查文件，不动用户数据，不删任何东西。

用法（由 安装环境.bat 调用，也可直接跑）：
    <env>\python.exe install_env.py            # 完整：依赖 + 校验
    <env>\python.exe install_env.py --check    # 只校验，不装
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")  # type: ignore[attr-defined]
    except Exception:
        pass

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "素材与源码"
SUITE = ROOT / "鉴真模型2"
FRONT = ROOT / "前端整合V3"
WORKSPACE_MODELS = ROOT / "_对话与产物" / "模型"

OK, BAD, WARN = "[OK]  ", "[FAIL]", "[WARN]"


def say(mark: str, text: str) -> None:
    print(f"{mark} {text}", flush=True)


def have(cmd: str) -> bool:
    return shutil.which(cmd) is not None


# ---------------------------------------------------------------- 依赖

def pip_install(req: Path) -> bool:
    if not req.is_file():
        say(WARN, f"没有 {req.name}，跳过")
        return True
    print(f"       pip install -r {req.relative_to(ROOT)}  （第一次会比较慢）", flush=True)
    r = subprocess.run(
        [sys.executable, "-m", "pip", "install", "-q", "--disable-pip-version-check",
         "-r", str(req)],
        cwd=str(SRC), text=True, errors="replace",
    )
    if r.returncode != 0:
        say(BAD, f"{req.name} 安装失败（看上面 pip 输出）")
        return False
    say(OK, f"{req.name} 依赖就绪")
    return True


def install_deps() -> bool:
    ok = True
    for name in ("requirements-server.txt", "requirements-client.txt"):
        ok = pip_install(SRC / name) and ok
    return ok


# ---------------------------------------------------------------- 校验

def check_artifacts() -> bool:
    """运行整套服务所需的全部文件。缺哪个就直说缺了会怎样。"""
    checks: list[tuple[Path, str, str]] = [
        (SRC / "server" / "api" / "main.py", "服务端源码", "没有它只能跑 dist 里的 exe"),
        (SRC / "dist" / "ShenYingServer" / "ShenYingServer.exe", "服务端 exe", "源码模式下可从 uvicorn 起，可不要"),
        (SRC / "configs" / "backend.bat", "后端档位配置", "端口与上游路径都从这里来，缺了起不来"),
        (SRC / "configs" / "server.yaml", "服务端配置（含阈值）", "缺了服务端起不来"),
        (SRC / "models" / "yunet.onnx", "YuNet 人脸检测", "缺了客户端圈不到脸"),
        (SRC / "models" / "face" / "gend_feat.onnx", "整脸生成特征模型 1.1GB", "缺了『生成人脸』这一轴静默失效"),
        (SRC / "models" / "face" / "face_gen_head.npz", "生成人头部分支 13KB", "同上"),
        (SUITE / "RealHuman-Detection-Suite-v2.1" / "RealHuman-Detection-Suite"
         / "rh-ai-detector" / "models" / "vision" / "gend.onnx", "GenD 视觉鉴真 1.1GB", "缺了就判定不了换脸"),
        (SUITE / "RealHuman-Detection-Suite-v2.1" / "RealHuman-Detection-Suite"
         / "rh-ai-detector" / "voice" / "models" / "tropa" / "model.onnx", "tropa 音频鉴真 1.2GB", "缺了就判定不了假声"),
        (WORKSPACE_MODELS / "asr" / "sensevoice" / "model.int8.onnx", "SenseVoice 语音转写 228MB", "缺了桌宠听不懂话，只能当纯球"),
        (WORKSPACE_MODELS / "asr" / "sensevoice" / "tokens.txt", "SenseVoice 词表", "同上一行"),
        (WORKSPACE_MODELS / "asr" / "vad" / "silero_vad.onnx", "Silero VAD 0.6MB", "缺了切不出句子"),
        (FRONT / "ui-shell" / "node_modules" / "electron" / "dist" / "electron.exe", "Electron 运行时", "缺了没有桌面窗口（可只跑 API）"),
        (FRONT / "ui-shell" / "web" / "index.html", "页面（壳直接加载这一份）", "缺了窗口一片白"),
        (ROOT / "悬浮球_定版" / "01_源码" / "ball_ui.py", "悬浮球源码", "缺了没有桌宠球，其它功能不受影响"),
    ]
    ok = True
    for path, label, note in checks:
        rel = path.relative_to(ROOT) if path.is_relative_to(ROOT) else path
        if path.is_file():
            size = path.stat().st_size
            say(OK, f"{label:<28} {size/1024/1024:>9.1f} MB  {rel}")
        else:
            say(WARN, f"{label:<28} {'':>9}     缺 → {note}")
            ok = False
    return ok


def ensure_secrets() -> None:
    real = SRC / "secrets.bat"
    sample = SRC / "secrets.sample.bat"
    if real.is_file():
        say(OK, "secrets.bat 已存在（key 放在这里，不入 git）")
        return
    if not sample.is_file():
        say(WARN, "secrets.sample.bat 也不在，跳过了")
        return
    shutil.copyfile(sample, real)
    say(WARN, "已从模板生成 素材与源码\\secrets.bat —— 里面的 change-me 要换成真实 key，否则复核全 403")


def check_env_vars() -> None:
    if os.environ.get("SHENYING_TOKEN"):
        say(OK, "SHENYING_TOKEN 已在环境里")
    else:
        say(WARN, "SHENYING_TOKEN 未设 —— launcher 会自动从 secrets.bat 读，手工起服务时要自己设")


# ---------------------------------------------------------------- 主流程

def main() -> int:
    ap = argparse.ArgumentParser(description="DualGuard 环境安装与校验")
    ap.add_argument("--check", action="store_true", help="只校验，不装依赖")
    args = ap.parse_args()

    print("=" * 66)
    print(" DualGuard 环境安装 / 校验")
    print("=" * 66)
    print(f"  包根    : {ROOT}")
    print(f"  Python  : {sys.version.split()[0]}  ({sys.executable})")
    print(f"  conda   : {'有' if have('conda') else '不在 PATH'}")
    print(flush=True)

    if sys.version_info < (3, 10):
        say(BAD, "Python 版本过低，需要 3.10+（推荐 3.11，和发行包一致）")
        return 2

    ok = True
    if not args.check:
        print("[1/3] 安装 Python 依赖")
        ok = install_deps() and ok
    else:
        print("[1/3] 跳过依赖安装（--check）")

    print("\n[2/3] 校验运行所需文件")
    ok = check_artifacts() and ok

    print("\n[3/3] 配置与密钥")
    ensure_secrets()
    check_env_vars()

    exe = ROOT / "DualGuard.exe"
    if exe.is_file():
        print("\n一键启动体检（DualGuard.exe --check）:")
        subprocess.run([str(exe), "--check"], cwd=str(ROOT))
    else:
        say(WARN, "包根没有 DualGuard.exe，双击启动不可用")

    print("\n" + "=" * 66)
    if ok:
        print(" 结论：可以启动。双击包根 DualGuard.exe")
    else:
        print(" 结论：有缺失（上面 [WARN]/[FAIL] 项）。缺模型时服务能起，但对应通道判不了。")
    print("=" * 66)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
