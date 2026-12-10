"""静音门控的离线回归测试 —— 不需要声卡，直接喂合成电平序列。

为什么要有这个：门控是"省流量"和"别切掉真话"之间的一条细线，参数改错一两 dB
就要么漏流量、要么把整句语音吞掉，而这两种错误在界面上都看不出来（界面只显示
一个 dBFS 数字）。所以把判定逻辑单独锁成用例，改参数先跑这个。

用法：
    python tools/test_vad_gate.py
    python tools/test_vad_gate.py --silence -55 --keepalive 1000
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from client.capture import AudioSource  # noqa: E402

CHUNK_MS = 250  # 每包 250ms，与 AUDIO_CHUNK_MS 一致


def _run(src: AudioSource, levels: list[float]) -> list[bool]:
    """按 250ms 一包推进虚拟时间，返回每包是否发出。"""
    out: list[bool] = []
    now = 0.0
    for dbfs in levels:
        now += CHUNK_MS / 1000.0
        send = src._should_send(dbfs, now)
        if send:
            src._last_sent = now
        out.append(send)
    return out


def _seq(dbfs: float, n: int) -> list[float]:
    return [dbfs] * n


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--silence", type=float, default=-55.0, help="静音阈值 dBFS")
    ap.add_argument("--hangover", type=int, default=400, help="尾音保持 ms")
    ap.add_argument("--keepalive", type=int, default=1000, help="静音心跳间隔 ms")
    args = ap.parse_args()

    def make() -> AudioSource:
        return AudioSource(
            gate=True,
            silence_dbfs=args.silence,
            hangover_ms=args.hangover,
            keepalive_ms=args.keepalive,
        )

    cases: list[tuple[str, list[float], int, int]] = []
    # (说明, 电平序列, 期望最少发出包数, 期望最多发出包数)

    # 10s 全静音：只靠心跳，应发出 keepalive 次左右
    n_quiet = int(10_000 / CHUNK_MS)
    per_sec = 1000 / CHUNK_MS
    cases.append(("10s 全静音 → 只发心跳", _seq(-240.0, n_quiet), 8, 12))

    # 2s 说话（8 包）夹在静音中间：说话段必须全发，静音段只留心跳
    speech = _seq(-30.0, 8)  # 2s
    mixed = _seq(-240.0, 8) + speech + _seq(-240.0, 8)
    cases.append(("说话段必须全发（不吞真话）", mixed, 8 + 3, 8 + 6))

    # 就是"门控关掉"的情形：全部发出
    src = make()
    src.gate = False
    all_out = _run(src, _seq(-240.0, 20))
    cases_off_ok = all(all_out)

    # 判据验证：低于阈值不发，高于阈值发
    src = make()
    low = _run(src, [-70.0])
    src2 = make()
    high = _run(src2, [-30.0])

    print(f"参数：silence={args.silence}dBFS hangover={args.hangover}ms keepalive={args.keepalive}ms\n")
    fails = 0

    def check(ok: bool, msg: str) -> None:
        nonlocal fails
        print(f"  [{'PASS' if ok else 'FAIL'}] {msg}")
        if not ok:
            fails += 1

    print("用例：")
    for name, levels, lo, hi in cases:
        got = sum(_run(make(), levels))
        ok = lo <= got <= hi
        check(ok, f"{name}：发出 {got} 包（期望 {lo}~{hi}）")

    check(all(all_out), "门控关闭时全部发出（不该有任何优化副作用）")
    check(low == [False], "单包 -70dBFS 低于阈值 → 不发")
    check(high == [True], "单包 -30dBFS 高于阈值 → 发")

    # 尾音保持：说话结束后的第一包必须继续发，不能把最后一个字切成半截
    src = make()
    tail = _run(src, _seq(-30.0, 4) + _seq(-100.0, 3))
    check(tail[4] is True, f"尾音保持 {args.hangover}ms：说话后第一包仍发出")
    check(sum(tail[4:]) >= 1, "尾音段至少发出一包，不整段丢掉")

    # 静音阈值附近不该抖动得太频繁（-56 与 -54 交替）
    src = make()
    jitter = _run(src, [-56.0, -54.0] * 6)
    sends = sum(jitter)
    check(sends <= 12, f"阈值附近抖动不额外放大流量：12 包中发出 {sends} 包")

    print(f"\n{'全部通过' if fails == 0 else f'{fails} 项失败'}")
    return 0 if fails == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
