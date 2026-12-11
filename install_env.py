#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""DualGuard 环境安装 / 校验脚本。

设计约束：
  1. .bat 里不能写中文路径字面量（cmd 按 OEM 码页解析字节，中文会被截断成 DIR_MISS），
     包里已经带了运行环境（运行环境\python311）时 bootstrap() 会直接跳过；只有该目录被删掉才需要本脚本重建，中文输出都交在这里。
  2. 本脚本幂等，而且**优先用本机已有的**：环境存在就复用，包已装就不再 pip。
  3. 只装依赖、只查文件，不动用户数据，不删任何东西。

三种模式：
    <env>\python.exe install_env.py             # 装依赖（只补缺）+ 校验
    <env>\python.exe install_env.py --check     # 只校验，不装
    <任意 python> install_env.py --bootstrap    # 找/建 shenying+rhai 两套环境（有就复用）
"""
from __future__ import annotations

import argparse
import json
import os
import re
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
SRC = ROOT / "程序"
SUITE = ROOT / "鉴真模型"
FRONT = ROOT / "界面"
WORKSPACE_MODELS = ROOT / "模型资源"
LOCAL_CFG = SRC / "configs" / "backend.local.bat"
VENV_ROOT = ROOT / ".venv"

OK, BAD, WARN = "[OK]  ", "[FAIL]", "[WARN]"

PYVER = "3.11"          # 和发行包一致
ENV_SY = "shenying"     # 服务端 + 桌宠 + 悬浮球 + 采集控制口
ENV_RH = "rhai"         # 上游 rh-ai-detector

# pip 包名 → 实际 import 名（不一样的那些）。键一律小写。
IMPORT_NAME = {
    "opencv-python-headless": "cv2",
    "opencv-python": "cv2",
    "scikit-learn": "sklearn",
    "pyyaml": "yaml",
    "python-multipart": "multipart",
    "windows-capture": "windows_capture",
    "pillow": "PIL",
    "sherpa-onnx": "sherpa_onnx",
    "protobuf": "google.protobuf",
}


def import_name(pkg: str) -> str:
    """pip 包名 → import 名。注意大小写：PySide6 的模块名就是 PySide6。"""
    key = pkg.lower().replace("_", "-")
    return IMPORT_NAME.get(key, pkg.replace("-", "_"))


def say(mark: str, text: str) -> None:
    print(f"{mark} {text}", flush=True)


def have(cmd: str) -> bool:
    return shutil.which(cmd) is not None


# ---------------------------------------------------------------- 依赖：只补缺

def req_names(req: Path) -> list[str]:
    """requirements 里的一级包名（去掉版本约束、extras、注释）。"""
    names: list[str] = []
    if not req.is_file():
        return names
    for line in req.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        name = line.split(";", 1)[0].strip()
        for sep in ("==", ">=", "<=", "~=", "!=", ">", "<", "["):
            name = name.split(sep, 1)[0]
        name = name.strip()
        if name:
            names.append(name)
    return names


def missing_in(py: str, names: list[str]) -> list[str]:
    """在指定解释器里逐个 find_spec，返回缺的那些（包名）。"""
    if not names:
        return []
    mods = {import_name(n): n for n in names}
    code = (
        "import importlib.util as u, json\n"
        f"mods={json.dumps(mods)}\n"
        "print(json.dumps([mods[m] for m in mods if u.find_spec(m) is None]))\n"
    )
    try:
        r = subprocess.run([py, "-c", code], capture_output=True, text=False, timeout=120)
    except Exception as exc:  # noqa: BLE001
        say(WARN, f"探测依赖时出错（{exc}），按全都缺处理")
        return names
    out = (r.stdout or b"").decode("utf-8", "replace").strip().splitlines()
    if not out:
        return names
    try:
        return list(json.loads(out[-1]))
    except Exception:  # noqa: BLE001
        return names


def ensure_deps(py: str, req: Path, label: str) -> bool:
    """已装的不动，只把缺的装一次。"""
    if not req.is_file():
        say(WARN, f"没有 {req.name}，跳过 {label}")
        return True
    names = req_names(req)
    miss = missing_in(py, names)
    if not miss:
        say(OK, f"{label}: {len(names)} 个包本机已有，跳过 pip")
        return True
    say(WARN, f"{label}: 缺 {len(miss)} 个 → {', '.join(miss)}")
    r = subprocess.run(
        [py, "-m", "pip", "install", "-q", "--disable-pip-version-check",
         "-r", str(req)],
        cwd=str(SRC), text=True, errors="replace",
    )
    if r.returncode != 0:
        say(BAD, f"{req.name} 安装失败（看上面 pip 输出）")
        return False
    left = missing_in(py, names)
    if left:
        say(BAD, f"装完仍缺：{', '.join(left)}")
        return False
    say(OK, f"{label} 依赖就绪")
    return True


def install_deps(py: str | None = None) -> bool:
    py = py or sys.executable
    ok = True
    for name in ("requirements-server.txt", "requirements-client.txt"):
        ok = ensure_deps(py, SRC / name, "服务端/桌宠") and ok
    return ok


# ---------------------------------------------------------------- 环境：有就复用

def detect_conda() -> Path | None:
    """conda.exe 在哪：PATH → 常见安装位置。"""
    exe = shutil.which("conda")
    if exe:
        return Path(exe)
    home = Path(os.environ.get("USERPROFILE", str(Path.home())))
    cands = [
        home / "miniconda3" / "Scripts" / "conda.exe",
        home / "anaconda3" / "Scripts" / "conda.exe",
        home / "miniforge3" / "Scripts" / "conda.exe",
        home / "mambaforge" / "Scripts" / "conda.exe",
        Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "miniconda3" / "Scripts" / "conda.exe",
        Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "anaconda3" / "Scripts" / "conda.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "miniconda3" / "Scripts" / "conda.exe",
    ]
    for c in cands:
        if c.is_file():
            return c
    return None


def detect_base_python() -> str | None:
    """系统里已有的 3.10+ 解释器（用来建 venv / 跑 bootstrap）。"""
    for name in ("python", "python3", "py"):
        exe = shutil.which(name)
        if not exe:
            continue
        try:
            r = subprocess.run([exe, "-c", "import sys;print('%d.%d'%sys.version_info[:2])"],
                               capture_output=True, text=True, timeout=30)
        except Exception:  # noqa: BLE001
            continue
        ver = (r.stdout or "").strip()
        if r.returncode == 0 and ver:
            major, _, minor = ver.partition(".")
            if major.isdigit() and minor.isdigit() and (int(major), int(minor)) >= (3, 10):
                return exe
    return None


def conda_env_python(conda: Path, name: str) -> str | None:
    """该 conda 环境存在就给出它的 python.exe 路径。"""
    try:
        r = subprocess.run([str(conda), "env", "list", "--json"],
                           capture_output=True, text=True, errors="replace", timeout=120)
        envs = json.loads(r.stdout or "{}").get("envs", [])
    except Exception:  # noqa: BLE001
        return None
    for e in envs:
        p = Path(e)
        if p.name.lower() == name.lower():
            py = p / ("python.exe" if os.name == "nt" else "bin/python")
            if py.is_file():
                return str(py)
    return None


def known_env_python(name: str) -> str | None:
    """本机已有的同名环境：conda 的 envs 目录、以及包内 .venv。

    先用"已知位置直接找"这一步，是因为 DSH / VS Code 之类可能带着一个假 conda，
    `conda env list` 有时看不到 `%USERPROFILE%\\.conda\\envs` 里的环境。
    """
    home = Path(os.environ.get("USERPROFILE", str(Path.home())))
    cands = [
        VENV_ROOT / name / ("Scripts/python.exe" if os.name == "nt" else "bin/python"),
        home / ".conda" / "envs" / name / "python.exe",
        home / ".conda" / "envs" / name / "bin" / "python",
        home / "miniconda3" / "envs" / name / "python.exe",
        home / "anaconda3" / "envs" / name / "python.exe",
        Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "miniconda3" / "envs" / name / "python.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "conda" / "conda" / "envs" / name / "python.exe",
    ]
    for c in cands:
        if c.is_file():
            return str(c)
    return None


def ensure_conda_env(conda: Path, name: str) -> str | None:
    py = conda_env_python(conda, name)
    if py:
        say(OK, f"conda 环境 {name} 已存在，直接用 → {py}")
        return py
    say(WARN, f"conda 环境 {name} 不存在，创建（python={PYVER}）")
    # 先走 conda-forge：新版 conda 对 repo.anaconda.com 的渠道要求先接受 ToS，
    # 非交互调用会直接报 CondaToSNonInteractiveError（2026-12-10 用户 U 盘拷到新机踩到）。
    # conda-forge 没有这个限制，且包更全；失败再退回默认渠道并打印该跑哪三条命令。
    attempts = [
        ([str(conda), "create", "-y", "-q", "-n", name, f"python={PYVER}",
          "--override-channels", "-c", "conda-forge"], "conda-forge"),
        ([str(conda), "create", "-y", "-q", "-n", name, f"python={PYVER}"], "默认渠道"),
    ]
    for cmd, label in attempts:
        r = subprocess.run(cmd, text=True, errors="replace")
        if r.returncode == 0:
            break
        say(WARN, f"用 {label} 创建失败（exit={r.returncode}）")
    else:
        say(BAD, f"conda create {name} 失败")
        print("     常见原因：这台机器的 conda 还没接受 Anaconda 渠道条款。两条任选：")
        print("       ① 接受条款后重跑本脚本：")
        print("          conda tos accept --override-channels --channel https://repo.anaconda.com/pkgs/main")
        print("          conda tos accept --override-channels --channel https://repo.anaconda.com/pkgs/r")
        print("          conda tos accept --override-channels --channel https://repo.anaconda.com/pkgs/msys2")
        print("       ② 或者直接用 conda-forge 手工建一次：")
        print(f"          conda create -y -n {name} python={PYVER} --override-channels -c conda-forge")
        print("     建好后再跑 程序\\tools\\launch_all.py，它会复用已有环境。")
        return None
    py = conda_env_python(conda, name)
    if py:
        say(OK, f"环境 {name} 就绪 → {py}")
    return py


def ensure_venv(base_py: str, name: str) -> str | None:
    """没有 conda 时用 venv，落在包内 .venv\\<name>，不污染系统 python。"""
    py = VENV_ROOT / name / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if py.is_file():
        say(OK, f"venv {name} 已存在，直接用 → {py}")
        return str(py)
    say(WARN, f"没有 conda，改用 venv：{py}")
    VENV_ROOT.mkdir(parents=True, exist_ok=True)
    r = subprocess.run([base_py, "-m", "venv", str(VENV_ROOT / name)],
                       text=True, errors="replace")
    if r.returncode != 0 or not py.is_file():
        say(BAD, f"venv {name} 创建失败")
        return None
    subprocess.run([str(py), "-m", "pip", "install", "-q", "--upgrade", "pip"],
                   text=True, errors="replace")
    say(OK, f"venv {name} 就绪 → {py}")
    return str(py)


def write_local_cfg(py_sy: str, py_rh: str) -> None:
    """把解释器路径写到 configs\\backend.local.bat，launch_all.py 会读它。"""
    LOCAL_CFG.parent.mkdir(parents=True, exist_ok=True)
    text = (
        "@echo off\r\n"
        "rem 由 install_env.py --bootstrap 生成（本机路径，不入 git）\r\n"
        f'set "PY_SY={py_sy}"\r\n'
        f'set "PY_RHAI={py_rh}"\r\n'
    )
    LOCAL_CFG.write_text(text, encoding="utf-8", newline="")
    say(OK, f"已写 {LOCAL_CFG.relative_to(ROOT)}（启动器会读这两个路径）")


def bundled_python() -> "Path | None":
    """随包交付的解释器：发布版把它放在 运行环境\\python311（第 3 现场零安装）。"""
    p = ROOT / "运行环境" / "python311" / "python.exe"
    return p if p.exists() else None


def bootstrap() -> int:
    py_bundled = bundled_python()
    if py_bundled:
        say(OK, f"用包里自带的解释器（不联网、不建环境）：{py_bundled}")
        rel = r"%~dp0..\..\运行环境\python311\python.exe"
        write_local_cfg(rel, rel)
        print("[2/2] 跳过装依赖：自带环境已装好")
        print("\n下一步：双击 02-一键启动.bat 或包根 DualGuard.exe")
        return 0
    print("[1/2] 找 Python 运行时（有就复用，没有才建）")
    conda = detect_conda()
    base = detect_base_python()
    if conda:
        say(OK, f"conda: {conda}")
    elif base:
        say(WARN, f"PATH 里没有 conda，系统 python: {base}")
    else:
        say(WARN, "PATH 里没有 conda 也没有 python，下面只查已知安装位置")

    envs: dict[str, str] = {}
    for name in (ENV_SY, ENV_RH):
        py = known_env_python(name)
        if py:
            say(OK, f"环境 {name} 本机已有，直接用 → {py}")
            envs[name] = py
            continue
        if conda:
            py = ensure_conda_env(conda, name)
            if not py and base:
                # conda 被渠道条款/网络/权限挡住时别判死：base 的 python 建个 venv 也能跑。
                say(WARN, f"conda 建不出 {name}，改用 venv 兜底（base python: {base}）")
                py = ensure_venv(base, name)
        elif base:
            py = ensure_venv(base, name)
        else:
            py = None
        if not py:
            say(BAD, f"环境 {name} 建不出来 —— 先装 Python 3.10+ 再重跑本脚本")
            return 2
        envs[name] = py

    py_sy, py_rh = envs[ENV_SY], envs[ENV_RH]
    print("\n[2/2] 装依赖（已装的跳过）")
    ok = ensure_deps(py_sy, SRC / "requirements-server.txt", "服务端/桌宠")
    ok = ensure_deps(py_sy, SRC / "requirements-client.txt", "采集/播放") and ok
    ok = ensure_deps(py_rh, SRC / "requirements-rhai.txt", "上游鉴真引擎") and ok
    write_local_cfg(py_sy, py_rh)

    print("\n接下来用服务端环境跑一次完整校验：", flush=True)
    subprocess.run([py_sy, str(ROOT / "install_env.py")], cwd=str(ROOT))
    return 0 if ok else 1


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
        (ROOT / "桌宠" / "01_源码" / "ball_ui.py", "悬浮球源码", "缺了没有桌宠球，其它功能不受影响"),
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
    say(WARN, "已从模板生成 程序\\secrets.bat —— 里面的 change-me 要换成真实 key，否则复核全 403")


def check_secrets_values() -> bool:
    """secrets.bat 里是否还留着模板占位值。

    2026-12-09 产品包通知里 2号 问的："要不要在环境自检里加一条
    secrets.bat 仍是 change-me → 红字提示？" —— 加，而且放在这里：
    01-环境自检.bat 只是一个壳（有 DualGuard.exe 就交给它 --check，否则调本文件），
    所以校验逻辑写在 Python 里，两条入口都能看到同一句结论。

    占位值不是"配置不完整"这种软警告：留着 change-me 起来以后，复核会一路
    403/401，而日志里只会写"上游没响应"——现场排查会绕很久。所以判 FAIL。
    """
    real = SRC / "secrets.bat"
    if not real.is_file():
        say(BAD, "secrets.bat 不存在 —— 复核与鉴权会全失败，先复制 secrets.sample.bat")
        return False
    try:
        raw = real.read_text(encoding="utf-8", errors="ignore")
    except OSError as exc:
        say(WARN, f"secrets.bat 读不出来（{exc.__class__.__name__}），跳过占位值检查")
        return True
    placeholders = {"change-me", "changeme", "your-key", "your-key-here", "xxx", ""}
    bad: list[str] = []
    for line in raw.splitlines():
        m = re.match(r'\s*set\s+"?([A-Za-z_][A-Za-z0-9_]*)=([^"\r\n]*)', line)
        if not m:
            continue
        name, value = m.group(1), m.group(2).strip()
        if value.lower() in placeholders or "change-me" in value.lower():
            bad.append(name)
    if bad:
        say(BAD, "secrets.bat 里还有模板占位值：" + "、".join(bad))
        say(BAD, "  → 换成真实 key，否则复核全 403/401（日志只会写'上游没响应'，很难查）")
        return False
    say(OK, "secrets.bat 的 key 已填（没有 change-me 占位值）")
    return True


def check_env_vars() -> None:
    if os.environ.get("SHENYING_TOKEN"):
        say(OK, "SHENYING_TOKEN 已在环境里")
    else:
        say(WARN, "SHENYING_TOKEN 未设 —— launcher 会自动从 secrets.bat 读，手工起服务时要自己设")


# ---------------------------------------------------------------- 主流程

def main() -> int:
    ap = argparse.ArgumentParser(description="DualGuard 环境安装与校验")
    ap.add_argument("--check", action="store_true", help="只校验，不装依赖")
    ap.add_argument("--bootstrap", action="store_true",
                    help="找/建 shenying+rhai 环境（本机已有就复用），写 backend.local.bat")
    args = ap.parse_args()

    if args.bootstrap:
        print("=" * 66)
        print(" DualGuard 环境准备（有就复用，没有才装）")
        print("=" * 66)
        print(f"  包根    : {ROOT}")
        print(flush=True)
        return bootstrap()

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
        print("[1/3] 安装 Python 依赖（已装的跳过）")
        ok = install_deps() and ok
    else:
        print("[1/3] 跳过依赖安装（--check）")

    print("\n[2/3] 校验运行所需文件")
    ok = check_artifacts() and ok

    print("\n[3/3] 配置与密钥")
    ensure_secrets()
    check_env_vars()
    ok = check_secrets_values() and ok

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
