"""`fusion.enter_p` 降档的回归（2026-12-09 由 0.70 → 0.65）。

守三件事：
1. **配置值本身**钉住：换脸类补丁实测 p_fake 0.76~0.83（`2号` 16:58），而会议链路里
   音频恒被 `audio_ai_threshold` 排除 ⇒ 融合只走人脸一路、再乘 0.9。0.70 时 p=0.76
   的整段**永远报不出来**（EMA 收敛到 0.684、停在灰区），现场"怎么试都不红"就是这个。
2. **首警批次数**：α=0.35、连 3 批，p=0.83/0.80/0.76 分别是第 6/7/8 批。演示脚本要按
   这个排时长——`2号` 那份"40 秒"对 0.76 档不够（还要算尖峰抑制吞掉的一批）。
3. **真人侧余量**不许被这一降吃掉：真人 28 段 EMA 峰 0.4541 × 0.9 = 0.4087，
   到 0.65 还有 0.24 的余地。

跑法：python tools\\test_enter_p_demo.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import yaml  # noqa: E402

from server.core.fusion import FusionConfig, Fuser  # noqa: E402
from server.core.session import is_spike  # noqa: E402

FAILED: list[str] = []
TOTAL = 0


def check(ok: bool, name: str, detail: str = "") -> None:
    global TOTAL
    TOTAL += 1
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""))
    if not ok:
        FAILED.append(name)


def load_fusion_cfg() -> dict:
    raw = yaml.safe_load((ROOT / "configs" / "server.yaml").read_text(encoding="utf-8"))
    return dict(raw.get("fusion") or {})


def batches_to_alarm(fusion_cfg: dict, p_face: float, enter_p: float,
                     start_ema: float = 0.30, limit: int = 40) -> int | None:
    """每批 6 秒（`interval_s`）喂一次 p_face，返回第几批触发告警。

    音频给 None：这是会议链路的常态——`audio_ai_threshold` 现在是 1.01，
    真人窗口达不到，音频整条被排除，融合只用人脸一路 ×0.9。
    """
    cfg = FusionConfig(**{**fusion_cfg, "enter_p": enter_p, "strong_extra": 0})
    f = Fuser(cfg)
    f.st.ema = start_ema
    for i in range(1, limit + 1):
        _out, alert = f.update(face_p=p_face, audio_p=None, now=i * 6.0)
        if alert:
            return i
    return None


def main() -> int:
    fusion = load_fusion_cfg()

    # --- 1. 配置值
    check(fusion.get("enter_p") == 0.65, "enter_p 定为 0.65（0.70 时 0.76 档永不报警）",
          str(fusion.get("enter_p")))
    check(fusion.get("exit_p") == 0.50, "exit_p 仍是 0.50（滞回带 0.15）",
          str(fusion.get("exit_p")))
    check(fusion.get("enter_hits") == 3, "仍是连 3 批才报警", str(fusion.get("enter_hits")))
    check(fusion.get("ema_alpha") == 0.35, "EMA α 不动", str(fusion.get("ema_alpha")))

    # --- 2. 前提：音频恒被排除 → 单模态 ×0.9
    audio_thr = float(fusion.get("audio_ai_threshold") or 0.0)
    check(audio_thr >= 1.0, "音频门槛 ≥1.0（会议链路真人达不到，恒被排除）", f"{audio_thr}")
    f = Fuser(FusionConfig(**{**fusion, "strong_extra": 0}))
    r, _ = f.update(face_p=0.80, audio_p=None, now=1.0)
    check(abs(r["ema"] - 0.72) < 1e-6, "单模态折 0.9 生效（0.80 → 0.72）", f"ema={r['ema']}")

    # --- 3. 首警批次数（演示脚本按这个排时长）
    want = {0.83: 6, 0.80: 7, 0.76: 8}
    for p_face, expect in want.items():
        got = batches_to_alarm(fusion, p_face, 0.65)
        check(got == expect, f"p={p_face:.2f} 第 {expect} 批报警（约 {expect * 6}s）", f"实际 {got}")

    # --- 4. 对照：0.70 下 0.76 档永远不报（本次降档的理由）
    never = batches_to_alarm(fusion, 0.76, 0.70)
    check(never is None, "对照：enter_p=0.70 时 p=0.76 永不报警", str(never))

    # --- 5. 真人余量
    real_ema_peak = 0.4541          # 7 人 28 段，见 configs/server.yaml 标定注释
    real_fused = real_ema_peak * 0.9
    margin = 0.65 - real_fused
    check(margin >= 0.20, "真人余量 ≥0.20（0.4541×0.9=0.4087 → 余 0.24）",
          f"{margin:.4f}")

    # --- 6. 尖峰抑制最多吞掉一批（演示时长要按 +1 批算）
    hist = [(0.0, 0.10), (6.0, 0.08)]
    first = is_spike(hist, 0.80, 12.0, exit_p=0.50)
    second = is_spike([(0.0, 0.10), (6.0, 0.08), (12.0, 0.80)], 0.81, 18.0, exit_p=0.50)
    check(first is True, "真→换脸首轮被判尖峰（吞一票）", str(first))
    check(second is False, "紧接着一轮不再算尖峰", str(second))

    print()
    if FAILED:
        print("FAILED:", "; ".join(FAILED))
        print(f"PASS {TOTAL - len(FAILED)} / {TOTAL}")
        return 1
    print(f"PASS {TOTAL} / {TOTAL}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
