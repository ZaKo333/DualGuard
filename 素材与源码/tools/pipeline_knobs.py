"""pipeline_knobs —— 把"信号在链路上被谁吃掉了"做成可以一键开关的清单。

为什么要有这个工具：客户端 → 服务端 → 融合层，这条链上有好几处开关在**主动削弱证据**
（单模态折 0.9、退化档往 0.5 收、档 2 多要一票、上传前缩到 384/q80……）。它们各自都有
当时的理由，但叠在一起会出现"画面明明是假的，界面一声不响"。排查时最怕逐个手改再忘回滚，
所以这里把每个开关注册成一条记录：看得见当前值、能一键关、能从备份回滚。

用法：
    python tools\\pipeline_knobs.py --list
    python tools\\pipeline_knobs.py --profile demo      # 演示用：关掉最凶的三个折扣
    python tools\\pipeline_knobs.py --set single_modal_penalty=off,degrade_shrink=off
    python tools\\pipeline_knobs.py --restore           # 从最近一次备份回滚

约定：`on` = 保持当前（削弱证据）的行为，`off` = 中和掉。改前自动备份到
`_对话与产物\\配置备份\\`，所以 --restore 永远能回去。

改完要重启服务端才生效（yaml 与 py 都是启动时读的）。
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent          # 素材与源码
PROJ = SRC.parent                                      # 仓库根
SERVER_YAML = SRC / "configs" / "server.yaml"
BACKEND_BAT = SRC / "configs" / "backend.bat"
FUSION_PY = SRC / "server" / "core" / "fusion.py"
DEGRADE_PY = SRC / "server" / "core" / "degradation.py"
CAPTURE_PY = SRC / "client" / "capture.py"
BACKUP_DIR = PROJ / "_对话与产物" / "配置备份"


# --------------------------------------------------------------------------- #
# 读写小工具：yaml 按顶层键切块，只动目标行，注释与顺序原样保留
# --------------------------------------------------------------------------- #
def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return ""


def write_text(path: Path, text: str, bom: bool = False) -> None:
    data = text.encode("utf-8")
    if bom:
        data = b"\xef\xbb\xbf" + data
    path.write_bytes(data)


def yaml_block_span(lines: list[str], block: str) -> tuple[int, int] | None:
    start = None
    for i, ln in enumerate(lines):
        if re.match(rf"^{re.escape(block)}\s*:\s*$", ln):
            start = i
            break
    if start is None:
        return None
    end = len(lines)
    for j in range(start + 1, len(lines)):
        if lines[j] and not lines[j][0].isspace() and not lines[j].lstrip().startswith("#"):
            end = j
            break
    return start, end


def yaml_get(block: str, key: str):
    lines = read_text(SERVER_YAML).splitlines()
    span = yaml_block_span(lines, block)
    if not span:
        return None
    start, end = span
    pat = re.compile(rf"^\s{{2,}}{re.escape(key)}\s*:\s*(.*?)\s*$")
    for i in range(start + 1, end):
        m = pat.match(lines[i])
        if m:
            raw = m.group(1)
            raw = raw.split("#")[0].strip() if "#" in raw else raw
            if raw in ("true", "false"):
                return raw == "true"
            try:
                return float(raw) if ("." in raw or "e" in raw.lower()) else int(raw)
            except ValueError:
                return raw.strip("'\"")
    return None


def yaml_set(block: str, key: str, value) -> str:
    """在 block 内设置 key；不存在就追加到块末尾（保住注释）。返回动作描述。"""
    text = read_text(SERVER_YAML)
    lines = text.splitlines()
    span = yaml_block_span(lines, block)
    if not span:
        raise SystemExit(f"[ERR] {SERVER_YAML.name} 里找不到顶层块 {block!r}")
    start, end = span
    pat = re.compile(rf"^(\s{{2,}})({re.escape(key)})\s*:\s*(.*?)\s*$")
    for i in range(start + 1, end):
        m = pat.match(lines[i])
        if m:
            lines[i] = f"{m.group(1)}{key}: {value}"
            write_text(SERVER_YAML, "\n".join(lines) + "\n", bom=True)
            return f"{block}.{key} → {value}"
    insert_at = end
    while insert_at > start + 1 and not lines[insert_at - 1].strip():
        insert_at -= 1
    lines.insert(insert_at, f"  {key}: {value}")
    write_text(SERVER_YAML, "\n".join(lines) + "\n", bom=True)
    return f"{block}.{key} 新增 = {value}"


def py_find(path: Path, pattern: str):
    text = read_text(path)
    matches = list(re.finditer(pattern, text, re.MULTILINE))
    return text, matches


def py_replace(path: Path, pattern: str, repl: str, *, expect: str) -> str:
    text, matches = py_find(path, pattern)
    if len(matches) != 1:
        raise SystemExit(f"[ERR] {path.name} 里 {expect} 命中 {len(matches)} 处（应为 1），拒绝写入")
    new = text[:matches[0].start()] + repl + text[matches[0].end():]
    write_text(path, new, bom=False)
    return f"{path.name}: {expect}"


# --------------------------------------------------------------------------- #
# 开关注册表
# --------------------------------------------------------------------------- #
def _degrade_factor():
    _, m = py_find(DEGRADE_PY, r"^GRADE_FACTOR\s*=\s*\{[^}]*\}")
    return m[0].group(0) if m else None


KNOBS = [
    {
        "id": "single_modal_penalty",
        "title": "单模态折 0.9",
        "where": "server.yaml → fusion.audio_ai_threshold",
        "why": "音频只要没被判'干净'就折 0.9；线上音频几乎永不被判干净，于是每帧都吃这 10%。",
        "get": lambda: yaml_get("fusion", "audio_ai_threshold"),
        "on": lambda: yaml_set("fusion", "audio_ai_threshold", 0.998),
        "off": lambda: yaml_set("fusion", "audio_ai_threshold", 1.01),
        "is_on": lambda v: v is not None and float(v) < 1.0,
    },
    {
        "id": "degrade_shrink",
        "title": "退化档收缩",
        "where": "server/core/degradation.py → GRADE_FACTOR",
        "why": "档位系数把分数往 0.5 收；而档位分不清真假（真人也常被判档 2），等于随机降权。",
        "get": _degrade_factor,
        "on": lambda: py_replace(DEGRADE_PY, r"^GRADE_FACTOR\s*=\s*\{[^}]*\}",
                                "GRADE_FACTOR = {0: 1.00, 1: 0.95, 2: 0.85}",
                                expect="GRADE_FACTOR"),
        "off": lambda: py_replace(DEGRADE_PY, r"^GRADE_FACTOR\s*=\s*\{[^}]*\}",
                                  "GRADE_FACTOR = {0: 1.00, 1: 1.00, 2: 1.00}",
                                  expect="GRADE_FACTOR"),
        "is_on": lambda v: bool(v) and "0.85" in v,
    },
    {
        "id": "degrade_extra_hit",
        "title": "档 2 多要一票",
        "where": "server/core/fusion.py → need_hits",
        "why": "`need_hits = enter_hits + (1 if grade >= 2 else 0)`；配合 8s 复核节奏，一个结论要等 4 次。",
        "get": lambda: "extra" if (py_find(FUSION_PY, r"need_hits = self\.cfg\.enter_hits \+ \(1 if grade >= 2 else 0\)")[1]) else "plain",
        "on": lambda: py_replace(FUSION_PY,
                                 r"need_hits = self\.cfg\.enter_hits \+ \(1 if grade >= 2 else 0\)",
                                 "need_hits = self.cfg.enter_hits + (1 if grade >= 2 else 0)",
                                 expect="need_hits 档位加罚"),
        "off": lambda: py_replace(FUSION_PY,
                                  r"need_hits = self\.cfg\.enter_hits( \+ \(1 if grade >= 2 else 0\))?",
                                  "need_hits = self.cfg.enter_hits",
                                  expect="need_hits 档位加罚"),
        "is_on": lambda v: v == "extra",
    },
    {
        "id": "strong_extra_hit",
        "title": "强证据快通道",
        "where": "server.yaml → fusion.strong_extra",
        "why": "单票上游原分 ≥ strong_p(0.93) 算 2 次命中；真样本 p 上界实测 0.782，留了余量。",
        "get": lambda: yaml_get("fusion", "strong_extra"),
        "on": lambda: yaml_set("fusion", "strong_extra", 1),
        "off": lambda: yaml_set("fusion", "strong_extra", 0),
        "is_on": lambda v: v is not None and int(v) > 0,
    },
    {
        "id": "static_gate",
        "title": "静态画面拒判",
        "where": "server.yaml → fusion.static_limit_s（或 fusion.py 默认 3.0）",
        "why": "连续静止 ≥3s 判'非实时采集'；举照片/暂停视频靠它拦，但静态一次演示流程也可能误伤。",
        "get": lambda: yaml_get("fusion", "static_limit_s"),
        "on": lambda: yaml_set("fusion", "static_limit_s", 3.0),
        "off": lambda: yaml_set("fusion", "static_limit_s", 100000.0),
        "is_on": lambda v: v is None or float(v) < 1000,
    },
    {
        "id": "client_face_patch",
        "title": "只传人脸补丁",
        "where": "client/capture.py → CaptureConfig.face_patch（yaml 里没有这个键）",
        "why": "关掉＝退回传整块 ROI。实测整块→384/q75 会把人脸像素预算让给背景，判别方向反转。",
        "get": lambda: (py_find(CAPTURE_PY, r"^    face_patch: bool = (True|False)$")[1] or [None])[0].group(1),
        "on": lambda: py_replace(CAPTURE_PY, r"^    face_patch: bool = (True|False)$",
                                 "    face_patch: bool = True", expect="face_patch"),
        "off": lambda: py_replace(CAPTURE_PY, r"^    face_patch: bool = (True|False)$",
                                  "    face_patch: bool = False", expect="face_patch"),
        "is_on": lambda v: v == "True",
    },
    {
        "id": "client_width",
        "title": "上传宽度上限",
        "where": "client/capture.py → CaptureConfig.max_width（yaml 里没有这个键）",
        "why": "384 长边把人脸压到几十像素；512 起步更接近上游训练的 224 原生脸。",
        "get": lambda: int((py_find(CAPTURE_PY, r"^    max_width: int = (\d+)$")[1] or [None])[0].group(1)),
        "on": lambda: py_replace(CAPTURE_PY, r"^    max_width: int = (\d+)$",
                                 "    max_width: int = 960", expect="max_width"),
        "off": lambda: py_replace(CAPTURE_PY, r"^    max_width: int = (\d+)$",
                                  "    max_width: int = 512", expect="max_width"),
        "is_on": lambda v: int(v) <= 384,
    },
    {
        "id": "client_quality",
        "title": "上传 JPEG 质量",
        "where": "client/capture.py → CaptureConfig.quality（yaml 里没有这个键）",
        "why": "q80 抹掉高频；深伪检测要的伪影正好在高频。88 是折中。",
        "get": lambda: int((py_find(CAPTURE_PY, r"^    quality: int = (\d+)$")[1] or [None])[0].group(1)),
        "on": lambda: py_replace(CAPTURE_PY, r"^    quality: int = (\d+)$",
                                 "    quality: int = 80", expect="quality"),
        "off": lambda: py_replace(CAPTURE_PY, r"^    quality: int = (\d+)$",
                                  "    quality: int = 88", expect="quality"),
        "is_on": lambda v: int(v) <= 80,
    },
]

PROFILES = {
    "demo": ["single_modal_penalty", "degrade_shrink", "degrade_extra_hit"],
    "all_off": [k["id"] for k in KNOBS],
    "all_on": [],           # 全部回 on 用 --restore 更稳
}


def backup() -> str | None:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    saved = []
    for src, prefix in ((SERVER_YAML, "yaml"), (FUSION_PY, "fusion"), (DEGRADE_PY, "degradation"), (CAPTURE_PY, "capture")):
        if src.exists():
            dst = BACKUP_DIR / f"{prefix}-{stamp}{src.suffix}"
            shutil.copy2(src, dst)
            saved.append(dst.name)
    return saved[0] if saved else None


def cmd_list() -> int:
    print(f"配置文件：{SERVER_YAML}")
    print(f"备份目录：{BACKUP_DIR}")
    print()
    for k in KNOBS:
        try:
            v = k["get"]()
            on = k["is_on"](v)
            flag = "弱化中(on)" if on else "已中和(off)"
        except SystemExit:
            raise
        except Exception as exc:                                  # noqa: BLE001
            v, on, flag = f"<读取失败: {exc}>", None, "?"
        print(f"[{flag:>10}] {k['id']}")
        print(f"             位置  {k['where']}")
        print(f"             当前  {v}")
        print(f"             理由  {k['why']}")
    return 0


def apply(ids: list[str], want_off: bool) -> int:
    knobs = {k["id"]: k for k in KNOBS}
    missing = [i for i in ids if i not in knobs]
    if missing:
        print(f"[ERR] 未知开关：{', '.join(missing)}")
        return 2
    b = backup()
    print(f"备份 → {BACKUP_DIR}（{b}）")
    for i in ids:
        k = knobs[i]
        act = (k["off"] if want_off else k["on"])()
        print(f"  {'关' if want_off else '开'}  {i}: {act}")
    print("\n改完要重启服务端（停止服务.bat → 启动服务.bat）才生效。")
    return 0


def cmd_restore() -> int:
    if not BACKUP_DIR.exists():
        print(f"[ERR] 没有备份目录：{BACKUP_DIR}")
        return 2
    groups = [("yaml", SERVER_YAML, "*"), ("fusion", FUSION_PY, "*"), ("degradation", DEGRADE_PY, "*"), ("capture", CAPTURE_PY, "*")]
    done = 0
    for prefix, target, _ in groups:
        cand = sorted(BACKUP_DIR.glob(f"{prefix}-*"), key=lambda p: p.stat().st_mtime)
        if not cand:
            print(f"  {prefix}: 无备份，跳过")
            continue
        shutil.copy2(cand[-1], target)
        print(f"  {prefix}: ← {cand[-1].name}")
        done += 1
    print(f"\n恢复 {done} 个文件。重启服务端后生效。")
    return 0 if done else 2


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="链路信号开关（可一键关、可回滚）")
    ap.add_argument("--list", action="store_true", help="列出全部开关与当前值")
    ap.add_argument("--profile", choices=sorted(PROFILES), help="按预置组合关闭")
    ap.add_argument("--set", help="k1=on,k2=off")
    ap.add_argument("--restore", action="store_true", help="从最近备份回滚")
    ap.add_argument("--json", action="store_true", help="--list 输出 JSON")
    args = ap.parse_args(argv)

    if args.json:
        out = []
        for k in KNOBS:
            v = k["get"]()
            out.append({"id": k["id"], "where": k["where"], "value": str(v), "risk_on": bool(k["is_on"](v))})
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    if args.restore:
        return cmd_restore()
    if args.set:
        ids = []
        for part in args.set.split(","):
            if "=" not in part:
                print(f"[ERR] 用法 name=on|off：{part}")
                return 2
            name, val = part.split("=", 1)
            name = name.strip()
            if val.strip().lower() not in ("on", "off"):
                print(f"[ERR] 只接受 on/off：{part}")
                return 2
            ids.append((name, val.strip().lower() == "off"))
        rc = 0
        for name, want_off in ids:
            rc = apply([name], want_off) or rc
        return rc
    if args.profile:
        return apply(PROFILES[args.profile], want_off=True)
    return cmd_list()


if __name__ == "__main__":
    sys.exit(main())
