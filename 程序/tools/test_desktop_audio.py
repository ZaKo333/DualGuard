"""页面能不能自己听到「电脑桌面声音」，靠这几处线要连着。

2026-12-13 现场：摄像头采集时语音卡是 -180 dBFS / rms 0.000。量过本机：
- 默认麦克风 `麦克风 (Steam Streaming Microphone)` → -180.0 dBFS（虚拟设备，全零样本）
- 默认扬声器回环 `扬声器 (2- Realtek(R) Audio)` → -17.8 dBFS、峰值 0.47（有声音）

所以问题不在模型，而在三条线：① 壳的 setDisplayMediaRequestHandler 只回 video，没给
系统声音；② 摄像头分支 audio:false，页面只能退到默认麦克风；③ 桌面声音只能从
getDisplayMedia 拿，且必须由壳映射成回环。

这个用例只查源码形状（不跑浏览器），四份前端拷贝都要一致，防止只改了一处。
"""
from __future__ import annotations

import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2]
COPIES = [
    "界面/ui-shell/web/monitor-core.js",
    "界面/ui-shell/web/monitor-live.js",
    "界面/web/monitor-core.js",
    "界面/web/monitor-live.js",
]

PASS = FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name} {detail}")


def main() -> int:
    print("[1] 壳：getDisplayMedia 要带系统声音")
    shell = (ROOT / "界面/ui-shell/main.js").read_text(encoding="utf-8")
    check("回调里有 audio: 'loopback'", "audio: 'loopback'" in shell)
    check("仍回 video: pick", "callback({ video: pick, audio: 'loopback' })" in shell)
    check("不支持时有兜底退回纯视频", "callback({ video: pick });" in shell)
    check("只告警一次（模块级标志，不是 self）", "let loopbackWarned = false;" in shell)

    print("[2] 页面：桌面音轨 + 摄像头分支 + 调用点（四份拷贝）")
    for rel in COPIES:
        p = ROOT / rel
        if not p.is_file():
            check(f"{rel} 存在", False)
            continue
        t = p.read_text(encoding="utf-8")
        check(f"{rel} 有 audioGetDesktop()", "async function audioGetDesktop()" in t)
        check(f"{rel} 只留音轨、停掉视频轨", "s.getVideoTracks().forEach" in t and "return new MediaStream(tracks)" in t)
        check(f"{rel} 摄像头分支补 desktopAudio", "desktopAudio = await audioGetDesktop()" in t)
        check(f"{rel} 声明 desktopAudio", "let desktopAudio = null;" in t)
        check(f"{rel} 调用点优先 desktopAudio", "audioAttach(desktopAudio || stream)" in t)

    print("[3] 四份拷贝必须逐字节一致（改一处忘一处就是现场 bug）")
    digs = {}
    for rel in COPIES:
        p = ROOT / rel
        if p.is_file():
            digs[rel] = p.read_bytes()
    pairs = [("界面/ui-shell/web/monitor-core.js", "界面/web/monitor-core.js"),
             ("界面/ui-shell/web/monitor-live.js", "界面/web/monitor-live.js")]
    for a, b in pairs:
        if a in digs and b in digs:
            check(f"{a} == {b}", digs[a] == digs[b])

    print(f"\n{PASS} 通过 / {FAIL} 失败")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
