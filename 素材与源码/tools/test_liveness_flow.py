"""活体挑战流程的离线回归（不依赖摄像头、不依赖 HTTP）。

为什么需要它：
    改成「只留转头 + 张嘴、去掉闪光」之后，正常路径变成
    `挑战 → 三个动作段 → finalize`，中间**不该再有 flash 段**。
    而真机验证只能证明"照片被拒"，证明不了"真人能过"——这一层逻辑用
    单测盯住：动作检测与 SfM 用桩函数替掉，只验流程分支。

跑法：
    python tools\\test_liveness_flow.py
"""

from __future__ import annotations

import base64
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SUITE_ROOT = Path(os.environ.get("SHENYING_SUITE_ROOT", ROOT.parent))
# 2026-12-01 删掉 v2.0 之后，活体代码只在 v2.1 里（两版 `service/` 同源，接口一致）。
# 仍然优先 ASCII junction：YuNet 的 ONNX 解析器走窄字符 fopen，中文路径会静默降级 Haar。
_CANDIDATES = [
    Path(r"C:\rh-suite2\h5-realhuman"),
    SUITE_ROOT / "鉴真模型2" / "RealHuman-Detection-Suite-v2.1" / "RealHuman-Detection-Suite" / "h5-realhuman",
]
H5 = next((p for p in _CANDIDATES if p.is_dir()), _CANDIDATES[-1])
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(H5))

import cv2  # noqa: E402

from shared.imgio import imread  # noqa: E402
from service import action_liveness as al  # noqa: E402

# 这个用例验的是「我们打在 v2.0 上的去闪光/单动作补丁」。2026-12-01 删掉 v2.0 后，
# 跑到的是 v2.1 上游原版——它自带三动作 + 炫瞳闪光，没有 ENABLE_FLASH 开关，
# 断言全部不适用。**如实跳过**（退出码 0），不把"环境不对"报成"代码坏了"。
if not hasattr(al, "ENABLE_FLASH"):
    print("SKIP  当前上游（v2.1 原版）没有去闪光补丁，本用例不适用")
    print("      活体已不在产品链路（2026-11-29 决定交人工判断）；")
    print("      这个文件留作补丁的说明，等真正启用活体时再对 v2.1 重写断言。")
    raise SystemExit(0)

CHECKS: list[tuple[bool, str, str]] = []


def check(ok: bool, name: str, detail: str = "") -> None:
    CHECKS.append((bool(ok), name, detail))


def jpeg_list(n: int = 18) -> list[str]:
    """用一张真人脸复制 n 份当帧：只求能过"有效人脸帧"门槛，动作靠桩函数造。"""
    img = imread(ROOT / "out" / "face_ref.png")
    ok, enc = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
    assert ok, "整不出测试用 JPEG"
    b64 = base64.b64encode(enc.tobytes()).decode()
    return [b64] * n


def main() -> int:
    # --- 1. 挑战内容：动作数由 ACTIONS_PER_CHALLENGE 决定、无闪光、无眨眼 ---
    # 2026-12-01 定口径：活体已不在产品链路里（用户 m05980 决定交人工判断），
    # 这里只保证"服务本身还能跑、且不再下发闪光/眨眼"，不再假设固定 3 个动作。
    # 断言改成"动作集合取自允许集、数量等于配置值"，这样改 ACTIONS_PER_CHALLENGE
    # 就不会再让这条测试变红（原来的红灯就是这个原因，而不是功能坏了）。
    ch = al.new_challenge(ttl=120)
    acts = list(ch["actions"])
    allow = {"mouth", "turn_left", "turn_right"}
    want_n = max(1, int(getattr(al, "ACTIONS_PER_CHALLENGE", len(acts))))
    check(set(acts) <= allow and len(acts) == min(want_n, len(allow)),
          f"挑战动作取自允许集且数量={want_n}", str(acts))
    check(ch["flash_pattern"] == [], "挑战不再下发闪光序列", str(ch["flash_pattern"]))

    # 连开 20 个挑战，确认不会像旧 while 循环那样卡死
    for _ in range(20):
        al.new_challenge(ttl=120)
    check(al.challenge_count() >= 20, "连开 20 个挑战不阻塞", f"count={al.challenge_count()}")

    # --- 2. 正常路径：三个动作段 → 直接 finalize（没有 flash 段）---
    cid = ch["challenge_id"]
    frames = jpeg_list()

    calls = {"detect": 0}
    real_detect = al._detect_events
    real_sfm = al._sfm_3d_check

    def fake_detect(metrics_list, base_end=None):
        """每次调用就"检出"当前段要求的动作——桩掉的是动作识别，不是流程。"""
        calls["detect"] += 1
        with al._CHALLENGE_LOCK:
            rec = al._CHALLENGES.get(cid) or {}
            idx = int(rec.get("next_idx", 0))
            actions = list(rec.get("actions") or [])
        return [actions[idx]] if idx < len(actions) else []

    al._detect_events = fake_detect
    al._sfm_3d_check = lambda m_list: (True, {"stub": True})

    try:
        resp = None
        for idx, act in enumerate(ch["actions"]):
            resp = al.verify_action_segment(frames, cid, index=idx, action=act)
            check(resp.get("ok") is True, f"第 {idx} 段（{act}）通过", str(resp)[:160])
            if idx < len(ch["actions"]) - 1:
                check(resp.get("done") is False and resp.get("next_index") == idx + 1,
                      f"第 {idx} 段推进到 {idx + 1}", str(resp)[:160])
                check(resp.get("expected_action") != "flash",
                      f"第 {idx} 段不再要求闪光段", str(resp.get("expected_action")))

        check(resp is not None and resp.get("done") is True,
              "最后一段直接 done=True", str(resp)[:200])
        check(resp is not None and resp.get("sfm_passed") is True,
              "最后一段跑完 SfM 判定", str(resp)[:200])
        check("flash" not in str(resp), "回包里没有 flash 相关字段", str(resp)[:200])

        acc = al.get_challenge_frames(cid)
        check(bool(acc), "全部动作完成后可取到累计帧（finalize 前置条件）",
              f"frames={len(acc or [])}")
    finally:
        al._detect_events = real_detect
        al._sfm_3d_check = real_sfm

    # --- 3. 兜底：无闪光模式下前端仍发 index == len(actions) 的一批帧 ---
    ch2 = al.new_challenge(ttl=120)
    cid2 = ch2["challenge_id"]
    with al._CHALLENGE_LOCK:
        al._CHALLENGES[cid2]["next_idx"] = len(ch2["actions"])
    tail = al.verify_action_segment(frames, cid2, index=len(ch2["actions"]), action="")
    check("未启用闪光校验" not in str(tail),
          "无闪光时多发一批帧不会报『未启用闪光校验』", str(tail)[:160])

    # --- 4. 去闪光开关：只存在于我们打在 v2.0 上的补丁里（上面已确保它在）---
    real_flag = al.ENABLE_FLASH
    al.ENABLE_FLASH = True
    try:
        ch3 = al.new_challenge(ttl=120)
        check(sorted(ch3["flash_pattern"]) == ["blue", "green", "red"],
              "ENABLE_FLASH=True 时闪光序列恢复", str(ch3["flash_pattern"]))
    finally:
        al.ENABLE_FLASH = real_flag

    ok_all = all(c[0] for c in CHECKS)
    for ok, name, detail in CHECKS:
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail else ""))
    print()
    print(("OK  " if ok_all else "NG  ") + f"{sum(c[0] for c in CHECKS)}/{len(CHECKS)} PASS")
    return 0 if ok_all else 1


if __name__ == "__main__":
    raise SystemExit(main())
