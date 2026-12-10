"""baseline 指标函数的离线自测（不需要服务端、不需要样本文件）。

    python tools\\test_baseline_metrics.py

指标算错比阈值算错更危险：EER 差 0.05 会让"这个方案能不能用"的结论直接反过来，
所以 AUC / EER / BPCER 三个都要用可以手算的例子钉住。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tools.baseline_run import Row, auc_of, bpcer_at_fpr, eer_of, parse_label, sample_scores  # noqa: E402

FAILED: list[str] = []


def check(ok: bool, name: str, detail: str = "") -> None:
    print(f"  {'PASS' if ok else 'FAIL'}  {name}{'' if not detail else '  ' + detail}")
    if not ok:
        FAILED.append(name)


def main() -> int:
    # 完全可分：假全高、真全低
    pos, neg = [0.90, 0.80, 0.70], [0.10, 0.20, 0.30]
    check(auc_of(pos, neg) == 1.0, "AUC 完全可分 = 1.0", f"实际 {auc_of(pos, neg)}")
    check(eer_of(pos, neg) == 0.0 or eer_of(pos, neg) == 0.0005, "EER 完全可分 ≈ 0", f"实际 {eer_of(pos, neg)}")

    # 完全不可分：分布相同 → AUC 0.5
    check(auc_of([0.5, 0.5], [0.5, 0.5]) == 0.5, "AUC 全并列 = 0.5", f"实际 {auc_of([0.5, 0.5], [0.5, 0.5])}")

    # 手算 EER：pos=[0.9], neg=[0.1]，阈值 0.9 时 FPR=0 TPR=1；阈值 0.1 时 FPR=1 TPR=1
    # FPR=FNR 只可能落在 FPR=0 与 FNR=0 之间，取最小差 → EER ≈ 0.0
    check(eer_of([0.9], [0.1]) == 0.0, "EER 单样本可分 = 0.0", f"实际 {eer_of([0.9], [0.1])}")

    # BPCER@FPR=1%：100 个真样本里只允许 1 个越线
    neg100 = [i / 100.0 for i in range(100)]          # 0.00~0.99
    pos1 = [0.999]
    bpcer, thr = bpcer_at_fpr(pos1, neg100, max_fpr=0.01)
    check(bpcer == 0.0, "BPCER@FPR1% 假全被抓住 → 0", f"bpcer={bpcer} thr={thr}")
    check(thr is not None and thr >= 0.99, "阈值落在 0.99 以上", f"thr={thr}")

    # 假样本分数偏低时，BPCER 应接近 1（全漏）
    bpcer2, _ = bpcer_at_fpr([0.05], neg100, max_fpr=0.01)
    check(bpcer2 == 1.0, "BPCER@FPR1% 假分数低 → 1.0", f"bpcer={bpcer2}")

    # 命名解析
    lab = parse_label("L2-fake-comfyui-01_office")
    check(lab.get("labelled") and lab["level"] == 2 and lab["is_fake"] and lab["tool"] == "comfyui",
          "解析 L2-fake-comfyui-01_office", str(lab))
    lab2 = parse_label("L0-real--01_office")
    check(lab2.get("labelled") and not lab2["is_fake"] and lab2["tool"] == "none",
          "解析 L0-real--01_office（工具位留空）", str(lab2))
    check(not parse_label("smoke-test").get("labelled"), "不合规命名判为未标注")

    # 样本级聚合：视频帧行不参与，只用 round_id==0 的汇总行
    rows = [
        Row("L0-real--01_office.mp4", "video", round_id=1, p_fake_pipe=0.9),
        Row("L0-real--01_office.mp4", "video", round_id=0, p_fake_pipe=0.3),
        Row("L2-fake-x-01_office.mp4", "video", round_id=0, p_fake_pipe=0.7),
    ]
    s = sample_scores(rows, "video", "p_fake_pipe")
    check(s.get("L0-real--01_office.mp4") == 0.3, "视频只用整段汇总行", str(s))
    check(len(s) == 2, "两个样本聚合成两条", str(s))

    # 音频同一样本多窗口取 max
    arows = [
        Row("L2-real--03_voice.wav", "audio", round_id=1, p_fake_pipe=0.2),
        Row("L2-real--03_voice.wav", "audio", round_id=2, p_fake_pipe=0.6),
    ]
    sa = sample_scores(arows, "audio", "p_fake_pipe")
    check(sa.get("L2-real--03_voice.wav") == 0.6, "音频多窗口取 max", str(sa))

    print(f"\n{'全部通过' if not FAILED else '失败：' + '、'.join(FAILED)}")
    return 0 if not FAILED else 1


if __name__ == "__main__":
    raise SystemExit(main())
