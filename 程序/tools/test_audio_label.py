"""语音通道卡的「状态」必须来自复核器，不能是写死的 off。

2026-12-13：主人对着截图问「音频模型为什么未接入？」——页面那张卡的 `backend` 其实是
`AudioStream.probe()` 里写死的 `"off"`，而复核器（`/api/model-info` 的 `audio.available`）
是 `true`、还在跑。这个用例钉住三件事：

1. 复核器可用时 `backend` 变成 `recheck`（页面据此显示「语音复核」），并保留真名 `backend_name`；
2. 不可用时把复核器给的原因透出来，别只说「未接入」；
3. 采到的是数字静音（-180 dBFS）时，提示要指向音源，而不是让人以为模型坏了。
"""
from __future__ import annotations

import pathlib
import sys

import numpy as np

SRC = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SRC))

from server.core.audio import SILENT_DBFS, SR, AudioStream, overlay_recheck  # noqa: E402

PASS = FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name} {detail}")


def silence(ms: int = 400) -> bytes:
    return (np.zeros(int(SR * ms / 1000), dtype="<i2")).tobytes()


def tone(ms: int = 400, amp: float = 0.3) -> bytes:
    n = int(SR * ms / 1000)
    t = np.linspace(0, ms / 1000, n, endpoint=False)
    x = (amp * np.sin(2 * np.pi * 220 * t) * 32767).astype("<i2")
    return x.tobytes()


def main() -> int:
    print("[1] 数字静音会被标出来")
    st = AudioStream(window_s=0.2)
    st.push(silence(400))
    p = st.probe()
    check("probe 有 silent_input 键", "silent_input" in p, str(p.keys()))
    check("静音 → silent_input=True", p["silent_input"] is True, f"level={p.get('level_dbfs')}")
    check("静音电平 ≤ 阈值", float(p["level_dbfs"]) <= SILENT_DBFS, str(p["level_dbfs"]))

    st2 = AudioStream(window_s=0.2)
    st2.push(tone(400))
    p2 = st2.probe()
    check("有声音 → silent_input=False", p2["silent_input"] is False, f"level={p2.get('level_dbfs')}")

    print("[2] 复核器可用：backend=recheck，真名进 backend_name")
    info = {"backend": "remote", "available": True, "reason": "http://127.0.0.1:20091/api/v1/detect/voice"}
    out = overlay_recheck(dict(p2), info)
    check("backend=recheck", out["backend"] == "recheck", str(out.get("backend")))
    check("backend_name 保留 remote", out.get("backend_name") == "remote", str(out.get("backend_name")))
    check("available=True", out.get("available") is True)
    check("note 不再说未接入", "未接入" not in str(out.get("note")), str(out.get("note")))
    check("note 说明有声音才出分", "声音" in str(out.get("note")), str(out.get("note")))

    print("[3] 复核器不可用：透出原因，仍是 off")
    bad = {"backend": "off", "available": False, "reason": "未配置"}
    out2 = overlay_recheck(dict(p2), bad)
    check("backend=off", out2["backend"] == "off", str(out2.get("backend")))
    check("note 用复核器给的原因", out2.get("note") == "未配置", str(out2.get("note")))

    print("[4] 静音优先说音源问题（哪怕复核器可用）")
    out3 = overlay_recheck(dict(p), info)
    check("静音时 backend 仍是 recheck", out3["backend"] == "recheck", str(out3.get("backend")))
    note = str(out3.get("note"))
    check("note 指出数字静音", "静音" in note, note)
    check("note 给出可操作方向（回环/麦克风）", ("回环" in note) and ("麦克风" in note), note)

    print("[5] info 为空时不动 probe（不要凭空造状态）")
    raw = dict(p2)
    out4 = overlay_recheck(raw, None)
    check("None → 原样返回", out4 is raw and out4["backend"] == "off", str(out4.get("backend")))

    print("[6] 会话里真的接上了（源码形状，防止有人把 overlay 删掉）")
    sess = (SRC / "server" / "core" / "session.py").read_text(encoding="utf-8")
    check("session.py 导入 overlay_recheck", "overlay_recheck" in sess)
    check("_on_audio 里调用 overlay_recheck", "overlay_recheck(probe, self.audio_recheck.info())" in sess)

    print(f"\n{PASS} 通过 / {FAIL} 失败")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
