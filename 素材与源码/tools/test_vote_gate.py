"""复核轮次去重的回归测试。

要证明的一件事：**同一轮复核结论只投一票**，且新结论到来时两路能并进同一票。

背景：人脸复核 3s 一轮、音频 6s 一轮，采集是 12fps。改造前逐帧 `fuser.update`，
275 帧 / 9 轮复核 → 每个结论被当 30 条证据，`enter_hits=3` 在一个复核周期内就
"连续命中"，告警节奏变成帧率节奏。这个脚本就是钉住那个修复。

跑法：
    python tools\\test_vote_gate.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server.core.fusion import FusionConfig, Fuser, VoteGate  # noqa: E402

checks: list[tuple[bool, str, str]] = []


def check(ok: bool, name: str, detail: str = "") -> None:
    checks.append((bool(ok), name, detail))


def test_dedupe() -> None:
    gate = VoteGate(window_s=0.0)
    now = 1000.0
    check(gate.offer("face", 1, 0.91, now) is True, "首轮可以进队列")
    check(gate.offer("face", 1, 0.91, now) is False, "同一轮次重复投递被拒")
    check(gate.due(now) is True, "窗口 0 时立刻可投")
    vote = gate.take()
    check(vote is not None and vote["face"] == 0.91, "票里拿到分数",
          f"vote={vote}")
    check(gate.take() is None, "取过之后队列为空")
    # 同一轮次再投（模拟后续 30 帧都读到同一个 round_id）
    for _ in range(30):
        gate.offer("face", 1, 0.91, now)
    check(gate.due(now) is False, "旧轮次不会再排队")


def test_window_merges_two_channels() -> None:
    gate = VoteGate(window_s=1.0)
    gate.offer("face", 3, 0.80, 100.0)
    check(gate.due(100.2) is False, "窗口未到不投")
    gate.offer("audio", 2, 0.95, 100.5)
    # 两路齐了就立刻开票——这是 2026-11-29 真机改成"第二路一到就投"后的行为。
    # 原来按"最早一条等满 1s"取票，实测 10 票全是单模态：人脸 3s / 音频 6s 的轮次
    # 几乎不重合，另一路的新结论往往差半秒才到，票早投出去了。
    check(gate.due(100.6) is True, "两路齐了立即可投（不等窗口）")
    check(gate.due(101.0) is True, "到点可投")
    vote = gate.take()
    check(vote["face"] == 0.80 and vote["audio"] == 0.95, "两路并进同一票",
          f"rounds={vote['rounds']}")
    check(vote["rounds"] == {"face": 3, "audio": 2}, "票里带轮次号便于排查")


def test_only_new_round_votes() -> None:
    gate = VoteGate(window_s=0.0)
    gate.offer("face", 1, 0.9, 0.0)
    gate.take()
    gate.offer("face", 1, 0.9, 0.0)          # 老轮次
    check(gate.take() is None, "老轮次不产生新票")
    gate.offer("face", 2, 0.9, 0.0)          # 新轮次
    check(gate.take() is not None, "新轮次产生新票")


def test_none_value_rejected() -> None:
    gate = VoteGate(window_s=0.0)
    check(gate.offer("audio", 5, None, 0.0) is False, "None 不进投票队列")
    check(gate.take() is None, "空票不产生融合更新")


def test_fuser_rhythm() -> None:
    """3 轮复核结论 + 大量重复帧 → hits 只能按轮数涨，不能按帧数涨。

    2026-12-03 补：`strong_extra`（强证据快通道）默认 1，p>=0.93 的一票算 2 次命中，
    所以"hits 恰好等于轮数"只在关掉快通道时成立。这里分两段测：
      ① strong_extra=0 → hits == 轮数（证明帧数不会把 hits 顶上去）；
      ② 默认开（strong_extra=1, p=0.95 命中 strong_p）→ hits == 轮数 × 2（证明快通道生效）。
    """
    fuser = Fuser(FusionConfig(ema_alpha=0.35, enter_p=0.80, exit_p=0.55,
                               enter_hits=3, cooldown_s=10.0, strong_extra=0))
    gate = VoteGate(window_s=0.0)
    alerts = 0
    frames = 0
    for rid in range(1, 4):                  # 3 轮复核，每轮 10 帧重复
        for _ in range(10):
            frames += 1
            gate.offer("face", rid, 0.95, float(frames))
            if gate.due(float(frames)):
                vote = gate.take()
                _out, alert = fuser.update(vote["face"], vote["audio"], float(frames))
                alerts += int(alert)
    check(frames == 30, "构造了 30 帧", f"frames={frames}")
    check(fuser.st.hits == 3, "关掉快通道时 hits 只等于复核轮数",
          f"hits={fuser.st.hits}")
    check(alerts == 1, "只在第 3 轮触发一次告警（不是每帧都触发）", f"alerts={alerts}")

    # 强证据快通道：p=0.95 >= strong_p(0.93)，每轮算 2 次命中，3 轮即 6
    f_strong = Fuser(FusionConfig(ema_alpha=0.35, enter_p=0.80, exit_p=0.55,
                                  enter_hits=4, cooldown_s=10.0))
    gate2 = VoteGate(window_s=0.0)
    for rid in range(1, 4):
        for _ in range(10):
            gate2.offer("face", rid, 0.95, float(rid * 10))
        if gate2.due(float(rid * 10)):
            v = gate2.take()
            f_strong.update(v["face"], v["audio"], float(rid * 10))
    check(f_strong.st.hits == 6, "强证据每轮按 1+strong_extra 记命中",
          f"hits={f_strong.st.hits}")


def test_audio_invalid_round_does_not_vote() -> None:
    """403/超时那类轮次 p_fake=None：连票都不该有，也不该把融合打回 insufficient。"""
    gate = VoteGate(window_s=0.0)
    check(gate.offer("audio", 7, None, 0.0) is False, "无效轮次不入列")
    gate.offer("face", 4, 0.88, 0.0)
    vote = gate.take()
    check(vote["audio"] is None and vote["face"] == 0.88, "只剩单模态那一路")
    fuser = Fuser()
    out, _ = fuser.update(vote["face"], vote["audio"], 0.0)
    check(out["single_modal"] is True and out["basis"] == ["face"], "按单模态计",
          f"basis={out['basis']}")


def main() -> int:
    test_dedupe()
    test_window_merges_two_channels()
    test_only_new_round_votes()
    test_none_value_rejected()
    test_fuser_rhythm()
    test_audio_invalid_round_does_not_vote()

    passed = sum(1 for ok, _, _ in checks if ok)
    for ok, name, detail in checks:
        mark = "PASS" if ok else "FAIL"
        print(f"{mark} {name}" + (f"  [{detail}]" if detail else ""))
    print(f"\n{passed}/{len(checks)} PASS")
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
