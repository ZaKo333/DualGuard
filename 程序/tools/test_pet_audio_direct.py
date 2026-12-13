"""A 路径（单句直判）的确定性测试：不碰麦克风、不碰上游、不碰 PySide。

覆盖四件今天改出来的东西：
  1) `AudioRechecker.feed_utterance()` —— 短句补零到整窗、静音跳过、`maybe_start()` 关掉；
  2) `PetListener` 直判分支 —— 不看 ASR、不看「危险词窗口」，有声音就送；
  3) 判级与气泡去重 —— `p≥0.95` 一票 danger、直判连续两句 `≥0.85`、30 秒最多 2 个气泡；
  4) `ball_state_host.map_state()` —— `bubble=false` 只压气泡，不改球色。

跑法：`python tools/test_pet_audio_direct.py`，最后一行打印通过/失败数。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np

from server.core.audio_recheck import (AudioOutcome, AudioRecheckStats, AudioRechecker)
from server.core.pet_listener import PetListener

PASS = FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [ok] {name}")
    else:
        FAIL += 1
        print(f"  [XX] {name}  {detail}")


class FakeBackend:
    """记录每次送上去的样本数；分数由 `self.p` 决定。"""

    name = "fake"
    available = True
    reason = ""

    def __init__(self, p: float | None = 0.99) -> None:
        self.p = p
        self.chunks: list[int] = []

    def analyze(self, pcm16: bytes, sr: int = 16000) -> AudioOutcome:
        self.chunks.append(len(pcm16) // 2)
        n = len(pcm16) // 2
        return AudioOutcome(p_fake=self.p, verdict="ai", backend=self.name,
                            seconds=n / float(sr), windows=1, latency_ms=2800.0)


class SyncWorker:
    """同步执行：`submit` 立刻跑完，省得测里等线程。"""

    def __init__(self, rechecker) -> None:
        self.rk = rechecker
        self.dropped = 0

    def start(self, loop=None) -> None:  # noqa: D401 - 接口同名
        pass

    def stop(self) -> None:
        pass

    def submit(self, job) -> None:
        out = self.rk._analyze(job)
        self.rk._on_result(job, out, None, 0.35)


def make_rechecker(backend: FakeBackend, **kw) -> AudioRechecker:
    rk = AudioRechecker(backend, direct=True, direct_short_s=0.5, **kw)
    rk._worker = SyncWorker(rk)          # 换掉真线程，测里同步跑
    rk._started = True
    return rk


def speech(seconds: float, amp: int = 8000, seed: int = 7) -> np.ndarray:
    """一段"像说话"的窄带噪声：能量够高、又不是常数，能过 voiced_stats。"""
    rng = np.random.default_rng(seed)
    n = int(16000 * seconds)
    t = np.arange(n) / 16000.0
    tone = np.sin(2 * np.pi * 220.0 * t) * 0.6 + rng.standard_normal(n) * 0.25
    return np.clip(tone * amp, -32768, 32767).astype(np.int16)


def main() -> int:
    print("\n== 1) feed_utterance：短句补零 / 静音跳过 / 周期触发关闭 ==")
    be = FakeBackend(p=0.99)
    rk = make_rechecker(be, window_s=4.04)
    win = int(4.04 * 16000)
    ok = rk.feed_utterance(speech(1.5).tobytes())
    check("1.5 秒的句子被送出去", ok is True)
    check("送上游的是整窗（补零到 4.04 秒）", be.chunks and be.chunks[-1] == win, str(be.chunks))
    check("记了一次 direct_runs", rk.stats.direct_runs == 1, str(rk.stats.snapshot()))

    short = rk.feed_utterance(speech(0.3).tobytes())
    check("0.3 秒的碎片不直判", short is False)
    check("记了一次 direct_short", rk.stats.direct_short == 1)

    silent = rk.feed_utterance(np.zeros(int(16000 * 2.0), dtype=np.int16).tobytes())
    check("纯静音不送", silent is False)
    check("记了一次 direct_skipped", rk.stats.direct_skipped == 1)
    check("静音没有多花上游一次", len(be.chunks) == 1, str(be.chunks))

    check("直判模式下 maybe_start() 恒 False", rk.maybe_start() is False)
    info = rk.info()
    check("info() 里 direct=true", info.get("direct") is True, str(info))
    check("info() 里有 direct_short_s", info.get("direct_short_s") == 0.5, str(info))
    check("直判延迟单独记了 p50", rk.stats.direct_p50_ms > 0, str(rk.stats.snapshot()))
    check("直判延迟没混进周期 p50", rk.stats.p50_ms == 0.0, str(rk.stats.snapshot()))

    print("\n== 2) PetListener 直判分支：不看 ASR、不看危险词窗口 ==")

    class Rk:
        """给 PetListener 用的最小复核器：只关心 feed/feed_utterance 有没有被调。"""

        def __init__(self) -> None:
            self.fed = 0
            self.sent = 0
            self.buffered_s = 0.0
            self.start_ok = False
            self._latest = None

        def feed(self, pcm16: bytes) -> None:
            self.fed += 1
            self.buffered_s = 1.5

        def feed_utterance(self, pcm16: bytes) -> bool:
            self.sent += 1
            return True

        def maybe_start(self) -> bool:
            return self.start_ok

        def latest(self):
            return self._latest

    class Utt:
        def __init__(self, pcm, text: str = "") -> None:
            self.pcm = pcm
            self.text = text
            self.speech_s = 1.5

    rk2 = Rk()
    pl = PetListener(rk2, direct=True)
    ev = pl.note_utterance(Utt(speech(1.5), text=""), now=100.0)
    check("直判：ASR 空也照样送", rk2.sent == 1, f"sent={rk2.sent} fed={rk2.fed}")
    check("直判：没有文本也出 thinking 而不是 error",
          ev is not None and ev.status == "thinking", str(ev))
    check("直判：文案是「听到了，正在判断…」",
          ev is not None and ev.message == "听到了，正在判断…", str(ev and ev.message))
    snap = pl.snapshot()
    check("快照直接给 direct=true", snap.get("direct") is True, str(snap))
    check("没文本的句子不计入 feed_without_text（那是周期路径的口径）",
          snap.get("feed_without_text") == 0, str(snap))

    print("\n== 3) 判级与气泡去重 ==")
    def lvl(p: float, at: float, direct: bool = True) -> str:
        return PetListener(Rk(), direct=True)._audio_level(p, direct, at)

    check("p=0.99 一票 danger", lvl(0.99, 10.0) == "danger")
    # 12-13 改：直判没有 warn 档。依据 audio-sentence-scan.csv 实测——
    # 真人 1.5s 短句最高 p=0.9275（p50 0.41），合成 1.5s 最低 0.9978。
    # 0.80~0.93 全是真人短句的地盘，给 warn 等于真人说话时闪黄球。
    check("p=0.86 单句不判（真人短句能到 0.93，不许 warn）", lvl(0.86, 11.0) == "none")
    # 连续两句 ≥0.85 才升 danger：同一个实例、两次调用
    pl_pair = PetListener(Rk(), direct=True)
    first = pl_pair._audio_level(0.86, True, 11.0)
    second = pl_pair._audio_level(0.88, True, 12.5)
    check("直判连续两句 ≥0.85 → danger",
          first == "none" and second == "danger", f"{first} → {second}")
    check("p=0.82 不判", lvl(0.82, 13.0) == "none")
    check("p=0.93 仍不判（贴着真人上界，宁可不出黄球）", lvl(0.93, 13.5) == "none")
    check("p=0.50 不判", lvl(0.50, 14.0) == "none")
    check("周期路径原样：p=0.94 ≥ ai_threshold 就是 danger（不分层）",
          lvl(0.94, 15.0, direct=False) == "danger")

    pl3 = PetListener(Rk(), direct=True, bubble_dedup_s=3.0, bubble_window_s=30.0, bubble_max=2)
    check("第一个气泡放行", pl3._allow_bubble(100.0) is True)
    check("3 秒内同句不重复", pl3._allow_bubble(101.0) is False)
    check("过了 3 秒放行第二个", pl3._allow_bubble(104.0) is True)
    check("30 秒内第 3 个被压", pl3._allow_bubble(110.0) is False)

    print("\n== 4) map_state：bubble=false 只压气泡，不改球色 ==")
    try:
        from tools.ball_state_host import map_state
    except Exception as exc:  # noqa: BLE001  PySide 不在时跳过
        print(f"  [skip] 导入 ball_state_host 失败（{type(exc).__name__}: {exc}）")
    else:
        base = {"status": "alert", "message_level": "danger", "message": "这段声音像是合成的",
                "age_s": 1.0, "stale": False}
        mon, color, msg = map_state(dict(base))
        check("正常 danger：监测中 + 红 + 有字", (mon, color) == (True, "high") and msg)
        mon2, color2, msg2 = map_state({**base, "bubble": False})
        check("bubble=false：仍是监测中 + 红", (mon2, color2) == (True, "high"), f"{mon2},{color2}")
        check("bubble=false：不弹字", msg2 is None, str(msg2))

    print("\n== 5) 统计面：新增三个计数键都在 snapshot 里 ==")
    snap = AudioRecheckStats().snapshot()
    for key in ("direct_runs", "direct_skipped", "direct_short", "direct_p50_ms"):
        check(f"stats 有 {key}", key in snap, str(snap.keys()))

    print(f"\n通过 {PASS} / 失败 {FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
