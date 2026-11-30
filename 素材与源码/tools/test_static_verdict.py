"""静止判决与权重的手工回归（不依赖网络 / 模型 / 声卡）。

守两件事：
1. 画面静止 ≥ static_limit_s 时**直接判非实时**（live=static），不靠模型分；
   而且只边沿告警一次——静止画面每帧都会超阈值，逐帧弹窗会把人烦死。
2. 双模态权重是 0.7 人脸 / 0.3 音频，配置改了融合值必须跟着变（别留硬编码）。

跑法：python tools\test_static_verdict.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server.core.fusion import FusionConfig, Fuser  # noqa: E402

FAILED: list[str] = []


def check(ok: bool, name: str, detail: str = "") -> None:
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""))
    if not ok:
        FAILED.append(name)


def main() -> int:
    cfg = FusionConfig()
    check(cfg.static_limit_s == 3.0, "默认静止阈值 3s", f"{cfg.static_limit_s}")
    check(abs(cfg.face_weight - 0.7) < 1e-9 and abs(cfg.audio_weight - 0.3) < 1e-9,
          "默认权重 0.7/0.3", f"{cfg.face_weight}/{cfg.audio_weight}")

    # --- 权重真的进了融合公式
    # 音频给 0.99：必须 ≥ audio_ai_threshold(0.98) 才算证据，否则会被判"低置信"排除
    f = Fuser(cfg)
    r, _ = f.update(0.9, 0.99, now=100.0)
    check(abs(r["ema"] - (0.7 * 0.9 + 0.3 * 0.99)) < 1e-6, "双模态按 0.7/0.3 加权",
          f"ema={r['ema']}")

    # --- 音频低置信（会议链路域失配区）：显示分数但不算证据，且不许把结论推成双模态
    f = Fuser(cfg)
    r, _ = f.update(0.9, 0.95, now=101.0)
    check(r.get("audio_weak") is True, "0.95 的音频应标低置信", str(r.get("audio_weak")))
    check(r.get("basis") == ["face"], "低置信音频不参与加权", str(r.get("basis")))
    check(abs(r["ema"] - 0.81) < 1e-6, "融合只用人脸那一路（0.9×0.9）", f"ema={r['ema']}")

    # --- 只有静止、没有任何分数：照样给出判决
    f = Fuser(cfg)
    r, alert = f.update(None, None, now=200.0, static_s=3.4)
    check(r.get("live") == "static", "无分数也能判非实时", f"live={r.get('live')}")
    check(r.get("level") == "high", "非实时按高危处理", f"level={r.get('level')}")
    check(r.get("basis") == ["static"], "依据里写明是静止", str(r.get("basis")))
    check(alert is True, "首次越线触发告警", f"alert={alert}")
    check("非实时" in (r.get("live_note") or ""), "给出可读原因", str(r.get("live_note")))

    # --- 静止持续中不重复告警（边沿触发）
    alerts = 0
    for i in range(10):
        _r, a = f.update(None, None, now=201.0 + i, static_s=4.0 + i)
        alerts += int(a)
    check(alerts == 0, "静止持续期间不重复告警", f"alerts={alerts}")

    # --- 画面重新动起来后复位，下次静止还能再报一次
    _r, _a = f.update(None, None, now=300.0, static_s=0.2)
    check(f.st.static_alerted is False, "恢复流动后复位", str(f.st.static_alerted))
    _r2, a2 = f.update(None, None, now=320.0, static_s=3.1)
    check(a2 is True, "再次静止能再报一次", f"alert={a2}")

    # --- 有分数但画面静止：分数不掩盖"非实时"
    f = Fuser(cfg)
    r, alert = f.update(0.05, 0.05, now=400.0, static_s=5.0)
    check(r.get("live") == "static", "分数很低也照判非实时", f"live={r.get('live')}")
    check(r.get("level") == "high", "静止压过'正常'档", f"level={r.get('level')}")
    check(alert is True, "有分数时同样边沿告警", f"alert={alert}")
    check("静止" in (r.get("note") or ""), "note 说明不是实时采集", str(r.get("note")))

    # --- 没到阈值就不判
    f = Fuser(cfg)
    r, alert = f.update(0.05, 0.05, now=500.0, static_s=2.9)
    check(r.get("live") == "live", "2.9s 还不算静止", f"live={r.get('live')}")
    check(alert is False, "未越线不告警", f"alert={alert}")

    # --- 传 0（老客户端不带 static_s）时行为与以前一致
    f = Fuser(cfg)
    r, _ = f.update(0.2, None, now=600.0)
    check(r.get("live") == "live" and "static_s" in r, "缺 static_s 时按实时处理",
          f"live={r.get('live')} static_s={r.get('static_s')}")

    total = 19
    print(f"\n{total - len(FAILED)}/{total} PASS")
    return 0 if not FAILED else 1


if __name__ == "__main__":
    raise SystemExit(main())
