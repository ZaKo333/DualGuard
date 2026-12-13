"""`start_pet()` 的环境注入：门控关了就必须带直判开关（2026-12-13 A 路径）。

为什么值得一条测试：`SHENYING_PET_AUDIO_DIRECT` 是**进程级**开关，写在
`launch_all.py` 里而不是 yaml 里，谁都看不见它。一旦哪天有人把这两行删了，
表现是"门控照样关着、音频照样在听，只是首警又退回十几秒"——现场极难发现。
所以这里把"有 --no-meeting-gate 就有 SHENYING_PET_AUDIO_DIRECT=1"钉住。

跑法：python tools/test_pet_direct_env.py
"""

from __future__ import annotations

import os
import pathlib
import sys
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import launch_all as la  # noqa: E402

TOTAL = 0
FAILED: list[str] = []


def check(ok: bool, name: str, detail: str = "") -> None:
    global TOTAL
    TOTAL += 1
    if ok:
        print(f"  [PASS] {name}" + (f"  [{detail}]" if detail else ""))
    else:
        FAILED.append(name)
        print(f"  [FAIL] {name}" + (f"  [{detail}]" if detail else ""))


class FakeProc:
    def poll(self):
        return None          # 还活着，别触发 [WARN] 分支


def run_start_pet(no_gate: bool, source: str | None = None) -> tuple[dict, list, list]:
    """跑一次 start_pet，返回 (传给 spawn 的 env, 命令行, spawn 调用参数)。"""
    caught: dict = {}

    def fake_spawn(name, cmd, cwd, env_extra):
        caught["name"] = name
        caught["cmd"] = list(cmd)
        caught["cwd"] = cwd
        caught["env"] = dict(env_extra)
        return FakeProc()

    env_patch = {"SHENYING_TOKEN": "dev-token"}
    if no_gate:
        env_patch["SHENYING_PET_NO_GATE"] = "1"
    if source is not None:
        env_patch["SHENYING_PET_SOURCE"] = source
    with mock.patch.dict(os.environ, env_patch, clear=False), \
            mock.patch.object(la, "spawn", fake_spawn), \
            mock.patch.object(la.time, "sleep", lambda *_a: None):
        # 先清干净，别让父进程的环境漏进来
        for k in ("SHENYING_PET_NO_GATE", "SHENYING_PET_SOURCE",
                  "SHENYING_PET_AUDIO_DIRECT"):
            if k not in env_patch:
                os.environ.pop(k, None)
        la.start_pet({"PY_SY": "python", "SHENYING_TOKEN": "dev-token"}, "http://127.0.0.1:8000")
    return caught.get("env", {}), caught.get("cmd", []), []


print("== 1. 门控关：直判开关必须跟着来 ==")
env, cmd, _ = run_start_pet(no_gate=True)
check(env.get("SHENYING_PET_AUDIO_DIRECT") == "1",
      "no_gate=True 时 env 带 SHENYING_PET_AUDIO_DIRECT=1", str(env))
check("--no-meeting-gate" in cmd, "命令行也带 --no-meeting-gate")
check(env.get("SHENYING_TOKEN") == "dev-token", "令牌照旧透传")

print("\n== 2. 门控开：不许偷偷开直判 ==")
env2, cmd2, _ = run_start_pet(no_gate=False)
check("SHENYING_PET_AUDIO_DIRECT" not in env2,
      "no_gate=False 时不注入直判开关（正式发版默认关）", str(env2))
check("--no-meeting-gate" not in cmd2, "命令行不带 --no-meeting-gate")

print("\n== 3. 音频源默认回环、可被环境变量覆盖 ==")
env3, cmd3, _ = run_start_pet(no_gate=True)
i = cmd3.index("--source") if "--source" in cmd3 else -1
check(i >= 0 and cmd3[i + 1] == "loopback", "默认 --source loopback（演示口径）",
      cmd3[i + 1] if i >= 0 else "no --source")
env4, cmd4, _ = run_start_pet(no_gate=True, source="mic")
j = cmd4.index("--source") if "--source" in cmd4 else -1
check(j >= 0 and cmd4[j + 1] == "mic", "SHENYING_PET_SOURCE=mic 能盖掉默认值")

print("\n== 4. 源码形状：两行注入写成一处、且和门控同一个条件 ==")
src = (ROOT / "tools" / "launch_all.py").read_text(encoding="utf-8")
check(src.count('pet_env["SHENYING_PET_AUDIO_DIRECT"] = "1"') == 1,
      "注入只出现一次（别在两处各写一遍）")
seg = src[src.find("def start_pet("):src.find("def ball_host_pids(")]
check("if no_gate:" in seg and 'pet_env["SHENYING_PET_AUDIO_DIRECT"]' in seg,
      "注入跟 --no-meeting-gate 用同一个 no_gate 条件")
check('spawn("pet", cmd, SRC, pet_env)' in seg, "spawn 用的是 pet_env，不是写字面量")

print(f"\n{'FAILED: ' + ', '.join(FAILED) if FAILED else 'ALL PASS'}  {TOTAL - len(FAILED)}/{TOTAL}")
raise SystemExit(1 if FAILED else 0)
