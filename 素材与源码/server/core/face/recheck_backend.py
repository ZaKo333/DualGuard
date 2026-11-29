"""把人脸通道接到"复核器"上：主链路每帧不再调模型，而是取最近一次复核结论。

为什么需要这一档：
    重模型（GenD 1.18GB）在 CPU 上单帧 0.7~0.9s，塞不进 12fps 的逐帧链路。
    但它可以每 3 秒看 8 帧给一个稳定结论。`face.backend: "recheck"` 就是把这条
    结论当作"当前帧的人脸分"——分数必然是**滞后的**，所以：

      1. 超过 `stale_s` 没有新结论就返回 None（"未接入"），绝不拿 30 秒前的分数冒充此刻；
      2. note 里写清"几秒前的复核结论 + 用了几帧"，UI 才能提示用户；
      3. 融合层把它当普通人脸分用，滞后期望由 `recheck.interval_s` 决定。

它不持有任何模型，真正的推理在 `server/core/recheck.py` 里跑（旁路线程）。
"""

from __future__ import annotations

from .base import FaceAnalyzer, FaceResult


class RecheckFaceAnalyzer(FaceAnalyzer):
    name = "recheck"

    def __init__(self, stale_s: float = 8.0):
        self.stale_s = float(stale_s)
        self._src = None            # callable() -> dict | None，由 Session 绑定到自己的复核器
        self._last_note = ""

    # 复核器永远"可用"：能不能出分要看有没有新结论，那是运行期的事
    @property
    def available(self) -> bool:
        return True

    @property
    def reason(self) -> str:
        return "复核器通道：每批 N 帧出一结论，非逐帧实时；分数滞后一个复核周期"

    def bind(self, src) -> None:
        """绑定取值函数。每个会话有自己的复核器（窗口是会话私有），所以必须逐会话绑。"""
        self._src = src

    def warmup(self) -> None:
        return None

    def analyze(self, frame_bgr, meta: dict) -> FaceResult | None:
        if self._src is None:
            return None
        try:
            latest = self._src()
        except Exception:  # noqa: BLE001 —— 取值失败不能让整条链路崩
            return None
        if not latest:
            return None

        p = latest.get("p_fake")
        age = latest.get("age_s")
        if p is None or age is None or float(age) > self.stale_s:
            # 还没有结论，或结论已经过期：诚实地说"没有"，而不是沿用旧分数
            return None

        verdict = str(latest.get("verdict", "uncertain"))
        frames = int(latest.get("frames", 0) or 0)
        ms = float(latest.get("latency_ms", 0.0) or 0.0)
        note = f"复核 {verdict} · {age:.1f}s 前 · {frames} 帧"
        self._last_note = note
        return FaceResult(
            p_fake=float(p),
            conf=float(latest.get("conf", 0.0) or 0.0),
            backend="recheck",
            latency_ms=ms,
            note=note,
            extra={"age_s": float(age), "verdict": verdict, "frames": frames},
        )
