"""退化感知（美颜/降噪）与融合降权的离线回归。

跑法：python tools/test_degradation.py
不依赖服务端、不依赖声卡、不依赖摄像头——素材来自 out/face_ref.png。
"""

from __future__ import annotations

import sys

sys.path.insert(0, ".")

import cv2

from server.core import degradation as dg
from server.core.fusion import FusionConfig, Fuser
from shared.imgio import imread

CHECKS: list[tuple[bool, str, str]] = []


def check(ok: bool, name: str, detail: str = "") -> None:
    CHECKS.append((bool(ok), name, detail))


def load_face(height: int = 320):
    img = imread("out/face_ref.png")
    if img is None:
        raise SystemExit("缺少素材 out/face_ref.png（先跑 tools/probe_roi_diag.py 生成一次）")
    s = height / img.shape[0]
    return cv2.resize(img, (int(img.shape[1] * s), height), interpolation=cv2.INTER_AREA)


def main() -> int:
    from tools.calibrate_degradation import beauty, pipeline, sharpen

    face = load_face()

    # --- 档位判定：清晰 / 轻微 / 重度 三档各走一遍
    g_clean = dg.estimate(face)
    check(g_clean["grade"] == 0, "原始清晰图判为档位 0",
          f"edge={g_clean['edge_density']:.4f} grade={g_clean['grade']}")

    g_pipe = dg.estimate(pipeline(face))
    check(g_pipe["grade"] == 0, "我们自己的 384宽+q75 管线不判退化",
          f"edge={g_pipe['edge_density']:.4f} grade={g_pipe['grade']}")

    g_beauty = dg.estimate(beauty(face, 0.03))
    check(g_beauty["grade"] >= 1, "磨皮 c=3% 至少判到档位 1",
          f"edge={g_beauty['edge_density']:.4f} grade={g_beauty['grade']}")

    g_heavy = dg.estimate(cv2.GaussianBlur(face, (0, 0), 2.5))
    check(g_heavy["grade"] == 2, "重高斯降噪判为档位 2",
          f"edge={g_heavy['edge_density']:.4f} hf={g_heavy['hf_ratio']:.4f}")

    # --- 已知盲区（P2-3）：磨皮+锐化回补会被判成清晰。原来写成 check(grade==0)
    #     锁现状，等于把一个"已知 bug 没修"伪装成 PASS，测试报告看不到盲区还在。
    #     改成 [SKIP]：不参与 PASS/FAIL 计数，run_tests 会把本脚本标为"跳过"；
    #     盲区真修好（grade>=1）的那天由数据侧重新启用并改成真正断言。
    g_trap = dg.estimate(sharpen(beauty(face, 0.03)))
    print(f"[SKIP] 已知盲区：磨皮+锐化仍判档位 0"
          f"（edge={g_trap['edge_density']:.4f} grade={g_trap['grade']}，锁现状非回归）")

    # --- shrink：只收缩不翻转
    check(abs(dg.shrink(0.9, 0) - 0.9) < 1e-9, "档位 0 不动分数", f"{dg.shrink(0.9, 0)}")
    # 2026-12-03 契约变更：折扣整体废弃（GRADE_FACTOR 三档全 1.00），shrink 变成恒等函数。
    # 保留这个函数是留给"以后真要恢复折扣"的位置，所以这里测的是"现在它不改变分数"，
    # 而不是删掉断言——删掉就没人守"档位不该再影响分数"这条决定了。
    check(all(abs(dg.shrink(0.9, g) - 0.9) < 1e-9 for g in (0, 1, 2)),
          "折扣已废弃：任何档位都不再改变分数",
          f"g0={dg.shrink(0.9, 0):.3f} g1={dg.shrink(0.9, 1):.3f} g2={dg.shrink(0.9, 2):.3f}")
    # 2026-12-01 口径：2 档系数从 0.60 放宽到 0.85（"糊≠假"），期望值按常量算，
    # 别再写死 0.26——那样每次调系数都要改测试，等于把测试当第二个真值来源。
    want = 0.5 + (0.1 - 0.5) * dg.GRADE_FACTOR[2]
    check(abs(dg.shrink(0.1, 2) - want) < 1e-9, "低分向 0.5 抬起而不是压成 0",
          f"shrink(0.1,2)={dg.shrink(0.1, 2):.3f} want={want:.3f}")

    # --- 融合：同样的 face_p，退化帧不该推出同样高的融合分
    cfg = FusionConfig()
    f_clean = Fuser(cfg)
    r_clean, _ = f_clean.update(0.9, None, now=100.0, quality={"grade": 0, "factor": 1.0, "name": "清晰"})
    f_deg = Fuser(cfg)
    r_deg, _ = f_deg.update(0.9, None, now=100.0,
                            quality={"grade": 2, "factor": 0.5, "name": "明显磨皮/降噪"})
    check(r_deg["ema"] < r_clean["ema"], "退化帧的融合分低于清晰帧",
          f"clean={r_clean['ema']} degraded={r_deg['ema']}")
    check("degraded" in r_deg and "degraded" not in r_clean, "档位>0 时结果带 degraded 说明",
          f"keys={sorted(r_deg)}")
    check(r_deg["degraded"]["name"] == "明显磨皮/降噪", "degraded 里带档位名",
          str(r_deg["degraded"]))

    # --- 退化不该凭空造出告警
    f_long = Fuser(cfg)
    alerts = 0
    for i in range(20):
        _r, a = f_long.update(0.95, None, now=100.0 + i, quality={"grade": 2, "factor": 0.5, "name": "x"})
        alerts += int(a)
    check(alerts == 0, "连续 20 帧重度退化 + 高 p 不触发红色告警（0.95→0.725，EMA 不破 0.8）",
          f"alerts={alerts} ema={f_long.st.ema:.3f}")

    # --- 没有 quality 时行为不变（兼容旧调用方）
    f_old = Fuser(cfg)
    r_old, _ = f_old.update(0.9, None, now=100.0)
    check(abs(r_old["ema"] - round(0.9 * 0.9, 4)) < 0.01, "不传 quality 时与旧行为一致",
          f"ema={r_old['ema']}")

    # --- 退化联动：重度退化要多命中一次才报警（权重 0.7/0.3 下音频不再把它顶回 0.8+，
    #     但人脸被收缩后光靠"多一帧"仍然不够——这条用例守的是"别因为权重/系数变化
    #     把重度退化帧变成永远报不出来"这个洞）
    def first_alert_at(quality: dict | None) -> int:
        # strong_extra=0：这里测的是"基础命中节奏"（每轮 +1），不测强证据快通道；
        # 快通道由 tools/test_vote_gate.py 的 test_fuser_rhythm 单独覆盖。
        f = Fuser(FusionConfig(**{**cfg.__dict__, "strong_extra": 0}))
        for i in range(8):
            # 音频给 0.99（≥ audio_ai_threshold 0.98）才算"真双模态"；
            # 0.95 属会议链路低置信区，会被排除，融合只剩人脸那一路
            _r, a = f.update(0.95, 0.99, now=1000.0 + i, quality=quality)
            if a:
                return i
        return -1

    clean_at = first_alert_at({"grade": 0, "factor": 1.0})
    heavy_at = first_alert_at({"grade": 2, "factor": dg.GRADE_FACTOR[2], "name": "x"})
    check(clean_at == 2, "清晰画面第 3 帧报警（enter_hits=3）", f"at={clean_at}")
    # 2026-12-03 契约变更：折扣整体废弃（GRADE_FACTOR 三档全 1.00），
    # "重度退化要多命中一帧"这条门槛也一并没了 —— 糊不再影响报警节奏，
    # grade 只剩 UI 提示与 degraded_ratio 统计。这里断言"与清晰画面同拍"，
    # 哪天有人恢复折扣，这条会立刻变红，逼他想清楚门槛规则。
    check(heavy_at == clean_at, "重度退化不再拖慢报警节奏（折扣已废弃）",
          f"clean={clean_at} heavy={heavy_at}")

    f_weak = Fuser(cfg)
    r_weak, _ = f_weak.update(0.2, None, now=100.0, quality={"grade": 2, "factor": 0.5, "name": "x"})
    # 2026-12-01 起不再叫 evidence=weak：糊会被模型读成"合成"，再因为它把分数判成
    # 不可信就是罚两次。现在标 soft（提示项），结论仍由特征检测主导。
    check(r_weak.get("evidence") == "soft", "重度退化时结果带 evidence=soft",
          str(r_weak.get("evidence")))
    check("偏软" in (r_weak.get("note") or ""), "并给出可读原因", str(r_weak.get("note")))
    f_mild = Fuser(cfg)
    r_mild, _ = f_mild.update(0.2, None, now=100.0, quality={"grade": 1, "factor": 0.85, "name": "x"})
    check("evidence" not in r_mild, "轻微平滑不标 weak（只是打折，不是不可判）", str(r_mild.keys()))

    # --- 会话统计里能量化"这条会话有多少帧证据不可信"
    from server.core.session import SessionStats

    st = SessionStats()
    st.grades = {0: 6, 1: 3, 2: 1}
    snap = st.snapshot()
    check(abs(snap["degraded_ratio"] - 0.4) < 1e-6, "会话快照给出退化帧占比",
          f"ratio={snap['degraded_ratio']}")

    ok = 0
    for good, name, detail in CHECKS:
        print(("PASS " if good else "FAIL ") + name + (f"  [{detail}]" if detail else ""))
        ok += int(good)
    print(f"\n{ok}/{len(CHECKS)} PASS")
    return 0 if ok == len(CHECKS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
