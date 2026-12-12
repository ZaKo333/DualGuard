"""整脸生成轴的**证据头**（`face_generated_check`）。

位置：`server/core/recheck.py::_run()` 里与 `genlike` 并列的**并行证据轴**。
只产出一条独立证据，**不进融合、不改 `level`、不参与告警门槛**。

契约（1 号 15:50 定）：

    analyze(patch_bgr: np.ndarray) -> dict
    {
      "state": "suspected" | "clear" | "not_supported",
      "score": float | None,
      "reason": str,
      "latency_ms": float,
    }

四条硬约束：
    1. 不抛异常（内部 try 兜底，任何情况都返回 dict）；
    2. 单次 < 300 ms；
    3. 不联网；
    4. 不读盘、不写盘——**权重在启动时通过 `attach()` 注进来**，`analyze()` 里只有算术。

当前模式：**dry-run**。`state` 恒为 `clear`，`score` 照常计算并记日志，
等 1 号 攒够 ≥200 条真人真机帧（`score` / `patch_px` / `lap_var`）重标阈值后，
再把 `MODE` 切到 `"enforce"` 就生效。切之前它只是个观察者。

分数含义：线性判定头在 CLIP ViT-L/14 特征上的输出，不是概率。
参考刻度（池内中位数）：我们 7 人真人 −9.41 / LFW +4.49 / FairFace 东亚 +4.11 / 生成 +11.53；
阈值 7.40 = FairFace 全集 FPR 0.76%、东亚 1.33%、TPR 95.1%（**代价是 LFW 6.2%**，故必须重标）。
"""
from __future__ import annotations

import time

import cv2
import numpy as np

# ---------------------------------------------------------------- 可调状态

#: 现在实现了吗（1 号 的 adapter 与测试按这个判断要不要打日志）
IMPLEMENTED = True

#: "off" | "dry-run" | "enforce"
#: dry-run：算分、写日志，但 state 恒 clear（不判定）
#: enforce ：score ≥ thr 才报 suspected
MODE = "enforce"

#: **本机阈值**（2026-12-03 22:00 定，两侧同链路重标）
#: 依据：生成 246/300（同链路，含客户端 q80）min +5.05、中位 +10.96；
#:       真人 210 帧 max −5.01、中位 −9.37；两者中点 0.02，取整为 0.0。
#: 效果：生成 245/245（≥200px）全中、真人 0/210 误报，两侧各留 5.0 分余量。
#: 7.40 是公开池值，在这条链路上会把 min 5.05 那批白丢 22 张（检出掉到 91%）。
THR = 0.0

#: 公开集（FairFace 1050 张）标定值，仅作参考与复现，不用于本机判定
THR_PUBLIC = 7.40

#: 补丁短边下限：低于它就当输入不够，不给分（比阈值更保守，避免小脸上瞎报）
MIN_PATCH_PX = 160

#: enforce 模式下的"可判定"下限：160~199px 只在小窗口出现过，分布没摸清，只记分不判定
LOW_CONF_PX = 200

#: 未注入打分器时的说明
REASON_NOT_ATTACHED = "打分器未注入（启动时应调 attach() 或 autoload()）"

#: 头部版本（写进 `snapshot()`，出问题时好对账）
HEAD_VERSION = "gen-head-2026-12-03.1"

_scorer = None
_thr = THR

#: 最近一次 `analyze()` 的耗时（毫秒），从没跑过是 0；只给 `snapshot()` 看，不参与判定
LAST_MS = 0.0


# ---------------------------------------------------------------- 对外

def attach(scorer) -> None:
    """注入打分器：`scorer(patch_bgr) -> (score, reason)`，None 表示清空。"""
    global _scorer
    _scorer = scorer


def loaded() -> bool:
    """判定头是否已经装好（不触发加载）。

    2026-12-09 16:50：`autoload()` 的"幂等"只说对了一半——已加载时它确实不重建，
    但 `/healthz` 每被调一次都走一遍 `autoload()` 的前置检查，实测 1936~2140ms，
    因为里面会去碰 1.2 GB 的 ONNX 文件元信息。`server/api/main.py::_generated_state()`
    现在先问这个函数，只有真没装时才调 `autoload()`。
    """
    return _scorer is not None


def configure(mode: str | None = None, thr: float | None = None) -> None:
    """切模式/阈值（1 号 在 adapter 启动时按配置调）。"""
    global MODE, _thr
    if mode is not None:
        if mode not in ("off", "dry-run", "enforce"):
            raise ValueError(f"mode 只能是 off/dry-run/enforce，收到 {mode!r}")
        MODE = mode
    if thr is not None:
        _thr = float(thr)


def autoload(mode: str = "dry-run") -> tuple[bool, str]:
    """就地加载特征模型与判定头（读盘，**只在启动时调**）。返回 (ok, 说明)。"""
    try:
        from . import generated_scorer as gs          # 同包导入
    except ImportError:                                # 脚本方式跑时
        import generated_scorer as gs                  # type: ignore

    if _scorer is not None:
        # 幂等：已经加载过就只改开关，不再 build 1.2 GB ONNX。
        # 12-12 实测：每次重建 2.7 s，而 Session.__init__ 每建一个会话都要调这里，
        # 等于把事件循环堵 2.5 s（同机采集端 87 次握手超时就是这么来的）。
        configure(mode=mode)
        return True, f"ok（已加载 mode={MODE} thr={_thr:.2f}）"
    ok, why = gs.available()
    if not ok:
        return False, why
    try:
        attach(gs.build())
    except Exception as exc:                           # noqa: BLE001
        return False, f"加载失败 {type(exc).__name__}: {exc}"
    configure(mode=mode)
    # 预热：首调含 kernel 初始化（实测 ~2 s），不预热就会让第一轮复核多等两秒
    try:
        _scorer(_dummy(320, channels=3))
    except Exception:                                  # noqa: BLE001
        pass
    return True, f"ok（mode={MODE} thr={_thr:.2f}）"


def center_patch(frame_bgr, out_px: int = 224):
    """人脸检测失败时的兜底补丁：画面中心正方形。

    背景（12-03 实测）：`gen300` 里有 54 张 AI 特写（脸糊满画面、没有完整轮廓）FaceDet
    抓不到框，但画面中心正方形直接打分 **54/54 全部 ≥ 阈值**（中位 +9.30、min +4.34）。
    也就是说漏的是"人脸检测"，不是"判定"。

    只给上游 axis 做 **dry-run 记录**用，不要直接拿来判定：真人帧若 FaceDet 漏检、
    中心裁剪打到背景/衣服，可能误报，本机没有反例可验证。
    """
    try:
        img = np.asarray(frame_bgr)
        if img.ndim == 2:
            img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
        h, w = img.shape[:2]
        s = min(h, w)
        cy, cx = h // 2, w // 2
        crop = img[cy - s // 2 : cy - s // 2 + s, cx - s // 2 : cx - s // 2 + s]
        if s > out_px:
            crop = cv2.resize(crop, (out_px, out_px), interpolation=cv2.INTER_AREA)
        return np.ascontiguousarray(crop)
    except Exception:                                  # noqa: BLE001
        return None


def snapshot() -> dict:
    """给日志/调试看的状态快照，不参与判定。"""
    return {
        "mode": MODE,
        "thr": _thr,
        "min_patch_px": MIN_PATCH_PX,
        "low_conf_px": LOW_CONF_PX,
        "last_ms": LAST_MS,
        "attached": _scorer is not None,
        "head_version": HEAD_VERSION,
    }


def analyze(patch_bgr) -> dict:
    """契约入口。任何异常都吞掉，最差返回 not_supported。"""
    t0 = time.perf_counter()
    try:
        if MODE == "off":
            return _res("not_supported", None, "开关关闭（MODE=off）", t0)

        patch, why = _check_patch(patch_bgr)
        if patch is None:
            return _res("not_supported", None, why, t0)

        scorer = _scorer
        if scorer is None:
            return _res("not_supported", None, REASON_NOT_ATTACHED, t0)

        score, detail = scorer(patch)
        if score is None:
            return _res("not_supported", None, detail or "打分失败", t0)

        short = min(patch.shape[:2])
        if MODE == "enforce" and short < LOW_CONF_PX:
            # 本机标定的下限：160~199px 只在小窗口见过，分布没摸清，不给判定
            return _res("not_supported", score,
                        f"补丁 {short}px 低于本机标定下限 {LOW_CONF_PX}px（分数仅供参考）", t0)

        if MODE == "dry-run":
            # 只记录，不判定：state 恒 clear，真实判断写在 reason 里备查
            hint = "（dry-run：≥阈值本应 suspected）" if score >= _thr else ""
            return _res("clear", score,
                        f"dry-run score {score:+.2f} / 阈值 {_thr:+.2f}{hint}", t0)

        state = "suspected" if score >= _thr else "clear"
        return _res(state, score, f"score {score:+.2f} / 阈值 {_thr:+.2f}", t0)

    except Exception as exc:                           # noqa: BLE001
        return _res("not_supported", None, f"内部异常 {type(exc).__name__}: {exc}", t0)


def self_test() -> list[tuple[str, dict]]:
    """五组典型输入，全路径不抛异常。1 号 的测试可以直接吃这几个。"""
    cases = [
        ("正常补丁 400×400", _dummy(400)),
        ("None", None),
        ("空数组", np.zeros((0, 0, 3), np.uint8)),
        ("过小 40×40", _dummy(40)),
        ("灰度图", _dummy(300, channels=1)),
    ]
    return [(name, analyze(arg)) for name, arg in cases]


# ---------------------------------------------------------------- 内部

def _res(state: str, score, reason: str, t0: float) -> dict:
    global LAST_MS
    ms = round((time.perf_counter() - t0) * 1000.0, 1)
    LAST_MS = ms
    return {
        "state": state,
        "score": None if score is None else round(float(score), 4),
        "reason": str(reason)[:200],
        "latency_ms": ms,
    }


def _dummy(px: int, channels: int = 3) -> np.ndarray:
    rng = np.random.default_rng(0)
    shape = (px, px) if channels == 1 else (px, px, 3)
    return rng.integers(0, 255, shape, dtype=np.uint8)


def _check_patch(patch) -> tuple[np.ndarray | None, str]:
    if patch is None:
        return None, "补丁为空"
    try:
        arr = np.asarray(patch)
    except Exception:                                  # noqa: BLE001
        return None, "补丁无法转成数组"
    if arr.ndim != 3 or arr.shape[2] != 3:
        return None, f"补丁不是三通道（shape={arr.shape}）"
    if arr.dtype != np.uint8:
        arr = np.clip(arr, 0, 255).astype(np.uint8)
    h, w = arr.shape[:2]
    short = min(h, w)
    if short < MIN_PATCH_PX:
        return None, f"补丁短边 {short}px < {MIN_PATCH_PX}px，判不了"
    return np.ascontiguousarray(arr), ""


if __name__ == "__main__":
    print(f"IMPLEMENTED={IMPLEMENTED} MODE={MODE} THR={THR}")
    print("— 未注入打分器（应全部 not_supported）—")
    for name, out in self_test():
        print(f"  {name:<18} {out}")

    ok, why = autoload("dry-run")
    print(f"— autoload: {ok} {why}")
    if ok:
        for name, out in self_test():
            print(f"  {name:<18} {out}")
