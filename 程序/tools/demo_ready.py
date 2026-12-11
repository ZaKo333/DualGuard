"""演示前 60 秒自检 —— 一条命令回答"现在能不能上台演"。

和 `tools/demo_precheck.py` 的分工：
  * `demo_precheck.py` 查的是**接口与口径**（阈值、reason、契约、账本字段）；
  * 这个脚本查的是**这一台机器、这一刻**能不能真的演：
    三端口在不在、壳和球有没有窗口、桌宠有没有在听、靶子素材在不在、采集口能不能列出窗口。

用法
----
    python tools\\demo_ready.py            # 人看的清单
    python tools\\demo_ready.py --quiet    # 只打印最后的结论行（给 bat / 脚本用）
    python tools\\demo_ready.py --json     # 机器可读

退出码：0 = 全 PASS（或只有 WARN）；1 = 有 FAIL，别上台。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import socket
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "程序"
DEMO_DIR = ROOT / "演示素材"


def _suite_dir() -> Path:
    """上游套件位置：**先用启动器实际会用的那份**（包内 鉴真模型）。

    只有包内那份不在（开发机）才退到 C:\\rh-suite2 这个 ASCII junction。
    三方测试 P1-5：原来先看 junction，体检 PASS 但上游实际用中文路径那份，
    两边不是同一个目录 → 演示前自检假通过。
    """
    inner = ROOT.parent / "鉴真模型" / "RealHuman-Detection-Suite-v2.1" / "RealHuman-Detection-Suite"
    if inner.exists():
        return inner
    return Path(r"C:\rh-suite2")

def _demo_file(name: str, *dev_parts: str) -> Path:
    """发行包里素材集中在 演示素材\\，开发树里散在 鉴真基线测试/_qa（2026-12-11）。"""
    p = DEMO_DIR / name
    if p.is_file():
        return p
    return ROOT.joinpath(*dev_parts)


TARGET_VIDEO = _demo_file("AF_p02_to_p01.mp4",
                          "鉴真基线测试", "视频", "AI视频", "AI视频", "A_换女生", "AF_p02_to_p01.mp4")

PASS, WARN, FAIL, SKIP = "PASS", "WARN", "FAIL", "SKIP"
RESULTS: list[tuple[str, str, str, str]] = []   # (级别, 检查项, 实测, 说明)


def add(level: str, name: str, value: str, hint: str = "") -> None:
    RESULTS.append((level, name, value, hint))


def token() -> str:
    for name in ("secrets.bat", "configs/secrets.bat"):
        p = SRC / name
        if not p.is_file():
            continue
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            if "SHENYING_TOKEN=" in line:
                return line.split("SHENYING_TOKEN=", 1)[1].strip().strip('"').strip()
    return ""


def http_json(url: str, timeout: float = 6.0, headers: dict | None = None):
    req = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def port_open(port: int, host: str = "127.0.0.1", timeout: float = 1.5) -> bool:
    with socket.socket() as s:
        s.settimeout(timeout)
        return s.connect_ex((host, port)) == 0


# ---------------------------------------------------------------------------
# 1. 端口
# ---------------------------------------------------------------------------
PORTS = {
    8000: "服务端 API（判定的唯一来源）",
    20091: "上游鉴真套件（复核靠它打分）",
    8770: "采集控制口（网页的 CAPTURE 条走这个）",
}


def check_ports() -> None:
    for port, desc in PORTS.items():
        ok = port_open(port)
        add(PASS if ok else FAIL, f":{port}", "LISTEN" if ok else "没在听", desc)


# ---------------------------------------------------------------------------
# 2. 服务端口径
# ---------------------------------------------------------------------------
def check_backend() -> None:
    try:
        hz = http_json("http://127.0.0.1:8000/healthz", timeout=10)
    except Exception as exc:  # noqa: BLE001
        add(FAIL, "/healthz", f"ERROR {exc}", "服务端没起来或超时")
        return
    add(PASS if hz.get("ok") else FAIL, "/healthz", f"ok={hz.get('ok')} up={hz.get('uptime_s')}s", "")
    add(PASS if hz.get("generated_available") else WARN,
        "generated 轴", f"{hz.get('generated_reason')}",
        "整脸生成这条要不要用；缺模型只会少一轴，不影响幕4")
    add(PASS if hz.get("face_backend") == "recheck" else WARN,
        "画面鉴真后端", str(hz.get("face_backend")), "")
    add(PASS if hz.get("recheck_backend") == "remote" else FAIL,
        "复核后端", str(hz.get("recheck_backend")), "remote 才是走 20091 真鉴真；off 等于没在判")


# ---------------------------------------------------------------------------
# 3. 桌宠（幕2/幕5 靠它）
# ---------------------------------------------------------------------------
def _pid_alive(pid: int) -> bool:
    """进程还在不在（Windows：OpenProcess + GetExitCodeProcess==STILL_ACTIVE）。"""
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    h = k32.OpenProcess(0x1000, False, int(pid))          # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    try:
        code = wintypes.DWORD()
        if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
            return False
        return code.value == 259                          # STILL_ACTIVE
    finally:
        k32.CloseHandle(h)


def pet_process_alive() -> tuple[bool, str]:
    """桌宠进程在不在。优先 `out\\pet.pid`（launch_all 记账），再退到按命令行扫。"""
    import subprocess
    root = Path(__file__).resolve().parent.parent
    pid_file = root / "out" / "pet.pid"
    if pid_file.exists():
        try:
            pid = int(pid_file.read_text(encoding="utf-8").strip())
        except Exception:  # noqa: BLE001
            pid = 0
        if pid and _pid_alive(pid):
            return True, f"pid={pid}（out\\pet.pid）"
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "(Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
             "Where-Object { $_.CommandLine -like '*mic_cue.py*' } | "
             "Select-Object -First 1 -ExpandProperty ProcessId)"],
            capture_output=True, text=True, timeout=20,
        ).stdout.strip()
        if out.isdigit():
            return True, f"pid={out}（命令行扫到 mic_cue.py）"
    except Exception:  # noqa: BLE001
        pass
    return False, "没找到 mic_cue.py 进程"


def check_pet() -> None:
    tk = token()
    if not tk:
        add(FAIL, "token", "读不到 SHENYING_TOKEN", "程序\\secrets.bat 缺了")
        return
    try:
        st = http_json("http://127.0.0.1:8000/api/pet/state", headers={"X-API-Key": tk})
    except Exception as exc:  # noqa: BLE001
        add(FAIL, "桌宠状态", f"ERROR {exc}", "")
        return
    age = st.get("age_s")
    # 2026-12-09 19:10：桌宠只在"听到东西/状态变化"时推事件，平时不推心跳，
    # 所以 /api/pet/state 的 stale 在开场静默期一定是 true —— 拿它判"桌宠没起"
    # 会天天误报。先看进程活没活，再拿 stale 当"开场后还没听到声音"的提示。
    alive, how = pet_process_alive()
    if alive:
        add(PASS, "桌宠进程", how)
        if st.get("stale"):
            add(WARN, "桌宠状态新鲜度",
                f"status={st.get('status')} age={age}s",
                "进程在跑，但开场以来还没推过事件（说一句话或放一段音频就会刷新）")
    else:
        add(FAIL, "桌宠进程", how,
            "DualGuard.exe 没起它？手动：python tools\\mic_cue.py --quiet --source loopback --recheck --publish http://127.0.0.1:8000 --i-consent")
    meeting = st.get("meeting") or {}
    if meeting:
        add(PASS if meeting.get("active") else WARN, "会议识别",
            f"active={meeting.get('active')} app={meeting.get('app')} source={meeting.get('source')}",
            "幕2 要 active=true 且 source=known 才讲得漂亮")
    else:
        add(WARN, "会议识别", "还没有上报 meeting", "先触发一次事件再来看这一行")


# ---------------------------------------------------------------------------
# 4. 采集口能不能列出窗口（幕4 第一步）
# ---------------------------------------------------------------------------
def check_capture_port() -> None:
    try:
        data = http_json("http://127.0.0.1:8770/capture/windows", timeout=8)
    except Exception as exc:  # noqa: BLE001
        add(FAIL, "采集口 /capture/windows", f"ERROR {exc}", "8770 没起或报错")
        return
    wins = data.get("windows") or []
    add(PASS if wins else FAIL, "可抓窗口", f"{len(wins)} 个",
        "0 个说明枚举失败；幕4 要在这里选播放器")
    hit = [w for w in wins if "播放器" in (w.get("title") or "") or "Player" in (w.get("exe") or "")]
    if hit:
        add(PASS, "播放器窗口", f"{hit[0].get('title')} · {hit[0].get('exe')}", "幕4 的靶子")
    else:
        add(WARN, "播放器窗口", "没找到", "先把 AF_p02_to_p01.mp4 双击打开再自检")


# ---------------------------------------------------------------------------
# 5. 靶子素材
# ---------------------------------------------------------------------------
def check_target() -> None:
    if TARGET_VIDEO.is_file():
        mb = TARGET_VIDEO.stat().st_size / 1e6
        add(PASS, "靶子视频", f"{TARGET_VIDEO.name} {mb:.0f}MB", "")
    else:
        add(FAIL, "靶子视频", "缺", str(TARGET_VIDEO))


# ---------------------------------------------------------------------------
# 5b. 演示音频（幕3/幕5 全靠它，放录音跑回环；见 54 号剧本）
# ---------------------------------------------------------------------------
DEMO_AUDIO = [
    ("演示音频·合成声", _demo_file("合成声-领导转账.wav", "_qa", "demo", "合成声-领导转账.wav"), "python tools\\make_demo_audio.py 可重生成"),
    ("演示音频·真人正常", _demo_file("真人-正常.wav", "_qa", "demo", "真人-正常.wav"),
     "幕3 要它（真人视频没音轨、换脸视频有但台词是诈骗）：4号 录一句正常办公对话；"
     "没有就砍幕3（省 70 秒），别拿 L0/B 的诈骗音频顶"),
    ("演示音频·真人话术", _demo_file("真人话术.wav", "_qa", "demo", "真人话术.wav"),
     "幕5B 可选：没有就用 _qa\\demo\\真人-诈骗原声-26s.wav（已有，见下一行）"),
]

# 幕5B 的现成退路：从基线真人原声里剪出的 22 秒（「冒充公检法」那句在开头），实测 10 秒出结论。
SCAM_REAL_AUDIO = _demo_file("真人-诈骗原声-26s.wav", "_qa", "demo", "真人-诈骗原声-26s.wav")
SCAM_REAL_AUDIO_FALLBACK = _demo_file("真人-诈骗原声.wav", "_qa", "demo", "真人-诈骗原声.wav")


def check_demo_audio() -> None:
    """缺音频不拦上台（还能现场凑），但一定要在开演前看见它。"""
    for name, path, hint in DEMO_AUDIO:
        if path.is_file() and path.stat().st_size > 20_000:
            add(PASS, name, f"{path.name} {path.stat().st_size / 1024:.0f}KB", "")
        else:
            add(WARN, name, "缺", hint)

    # 幕5B 只要有一条真人诈话术就够：4号 录的优先，没有就用基线原声。
    recorded = _demo_file("真人话术.wav", "_qa", "demo", "真人话术.wav")
    if recorded.is_file() and recorded.stat().st_size > 20_000:
        add(PASS, "幕5B 素材", "4号 录的真人话术.wav", "")
    elif SCAM_REAL_AUDIO.is_file():
        add(PASS, "幕5B 素材", f"用真人-诈骗原声-26s.wav（实测 10 秒出 danger）", "")
    elif SCAM_REAL_AUDIO_FALLBACK.is_file():
        add(WARN, "幕5B 素材", "只有 141.9 秒原声，那句在 36 秒处", "剪一段 26s 起的 22 秒")
    else:
        add(WARN, "幕5B 素材", "缺", "幕5B 可只演 A，说真人那条用离线样本验过")



# ---------------------------------------------------------------------------
# 6. 两个窗口：壳 + 球
# ---------------------------------------------------------------------------
def window_titles() -> list[str]:
    """用 tasklist 拿有标题的窗口太麻烦，这里只问"进程在不在"。"""
    try:
        import subprocess

        out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True,
                             encoding="mbcs", errors="replace", timeout=15).stdout
    except Exception:  # noqa: BLE001
        return []
    return out.splitlines()


def _scan_ball_pid() -> int | None:
    """按命令行找真正在跑的球进程（out\\ball.pid 在"换进程重启"后会指向老 pid）。"""
    try:
        import subprocess

        ps = ("Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
              "Where-Object { $_.CommandLine -like '*ball_state_host*' } | "
              "Select-Object -First 1 -ExpandProperty ProcessId")
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                           capture_output=True, text=True, timeout=25,
                           encoding="utf-8", errors="replace")
        txt = (r.stdout or "").strip().splitlines()
        if txt and txt[0].strip().isdigit():
            return int(txt[0].strip())
    except Exception:  # noqa: BLE001
        return None
    return None


def check_windows() -> None:
    lines = window_titles()
    joined = "\n".join(lines).lower()
    has_shell = "electron.exe" in joined
    has_ball = "dgb"
    # 球是 python 进程，窗口标题 DGBall，tasklist 看不到标题；退回看进程与 pid 记账
    pid_file = SRC / "out" / "ball.pid"
    ball_pid = None
    if pid_file.is_file():
        try:
            ball_pid = int(pid_file.read_text(encoding="utf-8").strip())
        except ValueError:
            ball_pid = None
    alive = False
    if ball_pid:
        import ctypes

        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, ball_pid)
        if h:
            code = ctypes.c_ulong()
            ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
            ctypes.windll.kernel32.CloseHandle(h)
            alive = code.value == 259
    ball_note = f"pid={ball_pid} alive={alive}" if ball_pid else "没有 pid 记账"
    if not alive:
        # 2026-12-10 实测：改球径会"换进程重启"（ball_state_host._restart_with_scale），
        # 宿主的 out\ball.pid 记的还是老 pid，于是这里误报"球没在"。
        # 记账不可信，就退回按命令行扫进程——真在跑的那颗球会把 DGBall 画出来。
        real = _scan_ball_pid()
        if real:
            ball_note = f"pid={real}（pid 记账里是 {ball_pid}，已按进程纠正）"
            alive = True
    hint = "幕1/幕4 都要看这个窗口"
    if not has_shell and os.environ.get("ELECTRON_RUN_AS_NODE"):
        # 从这个环境里手动起壳会当场 TypeError: Cannot read properties of undefined (reading 'commandLine')
        hint = ("这台终端带着 ELECTRON_RUN_AS_NODE=1：先 set ELECTRON_RUN_AS_NODE= 再起壳，"
                "或者直接双击 DualGuard.exe（启动器里已 pop）")
    add(PASS if has_shell else FAIL, "监控台窗口", "electron 在跑" if has_shell else "没有 electron", hint)
    add(PASS if alive else WARN, "悬浮球进程", ball_note,
        "球要在画面里；藏起来了就点一次「召唤桌宠」")


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def check_upstream_link() -> None:
    """上游套件在仓库外那条 junction 上，断了/换 key 都是静默失效。

    2026-12-09 两次实测：① 项目目录改名后 `C:\\rh-suite2` 变死链，上游起不来，
    只报一句「上游代码不存在」；② 手工起 `app.py` 没带 `RHAI_API_KEY` 时上游会
    自己 `secrets.token_hex(32)` 生成一把新 key 写进 `.env`，我们的请求全部 403，
    界面上表现成「复核一直没结论」，跟算法不认几乎分不开。
    """
    link = _suite_dir()
    app = link / "rh-ai-detector" / "app.py"
    if app.is_file():
        add(PASS, "上游套件链接", str(link), "")
    else:
        add(FAIL, "上游套件链接", f"{link} 走不通", "跑 tools\\launch_all.py 会自动重建链接，包内会用 鉴真模型 那份")
        return
    key_secret = _bat_value(SRC / "secrets.bat", "SHENYING_RECHECK_KEY")
    key_env = _dotenv_value(link / "rh-ai-detector" / ".env", "RHAI_API_KEY")
    if not key_env:
        add(FAIL, "上游 key", ".env 里没有 RHAI_API_KEY", "上游不接受任何请求")
        return
    if key_secret and key_env != key_secret:
        add(FAIL, "上游 key", f".env {len(key_env)} 位 ≠ secrets.bat {len(key_secret)} 位",
            "被自动生成覆盖了：把 secrets.bat 的 SHENYING_RECHECK_KEY 写回 .env，再重启上游")
        return
    add(PASS, "上游 key", f"一致（{len(key_env)} 位）", "")


def _bat_value(path: Path, name: str) -> str:
    try:
        txt = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    m = re.search(rf"^\s*(?:set\s+)?{name}\s*=\s*\"?([^\"\r\n]+)\"?", txt, re.M | re.I)
    return (m.group(1) or "").strip() if m else ""


def _dotenv_value(path: Path, name: str) -> str:
    try:
        txt = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    m = re.search(rf"^\s*{name}\s*=\s*\"?([^\"\r\n]+)\"?", txt, re.M)
    return (m.group(1) or "").strip() if m else ""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="演示前 60 秒自检")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    check_ports()
    check_backend()
    check_upstream_link()
    check_pet()
    check_capture_port()
    check_target()
    check_demo_audio()
    check_windows()

    fails = [r for r in RESULTS if r[0] == FAIL]
    warns = [r for r in RESULTS if r[0] == WARN]

    if args.json:
        print(json.dumps([{"level": l, "item": n, "value": v, "hint": h} for l, n, v, h in RESULTS],
                         ensure_ascii=False, indent=2))
        return 1 if fails else 0

    if not args.quiet:
        print(f"演示自检 · {ROOT.name}")
        print("-" * 78)
        for level, name, value, hint in RESULTS:
            print(f"[{level}] {name:<22} {value}")
            if level in (FAIL, WARN) and hint:
                print(f"         └ {hint}")
        print("-" * 78)

    total = len(RESULTS)
    if fails:
        print(f"结论：**别上台** —— {len(fails)} 项 FAIL / {len(warns)} 项 WARN / 共 {total} 项")
        for _, name, value, _ in fails:
            print(f"  · {name}: {value}")
        return 1
    print(f"结论：可以上台 —— 0 FAIL / {len(warns)} 项 WARN / 共 {total} 项")
    return 0


if __name__ == "__main__":
    sys.exit(main())
