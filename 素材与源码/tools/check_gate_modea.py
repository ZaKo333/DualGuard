"""模式 A 闸门自检：补丁里"没有人脸"时，判定轴必须拒绝给分。

2026-12-05 的撤与留之争，最后落在两种失败模式上（2号 17:35 的分法）：
  模式 A：补丁里根本不是人脸（背景块 / 纯色 / 噪声）
  模式 B：补丁里是"看起来像脸的非脸"（p08 的手）—— 闸门抓不到，归 T13 短时记忆

这个脚本只验模式 A：五个合成/截取样本，要求
  1) 补丁内检不出人脸；
  2) 判定头本身会给出 **过阈值** 的分数（说明闸门不是可选项）；
  3) 加闸门后一律 `not_supported`。

用法：
  python 素材与源码\\tools\\check_gate_modea.py            # 自检，打印表并断言
  python 素材与源码\\tools\\check_gate_modea.py --json     # 附机器可读输出
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import score_generated as sg
from client.facedet import FaceDet
from server.core.face import generated_head

OUT = sg.OUT_DIR


def samples() -> dict[str, np.ndarray]:
    vp = next(p for p in sg.WS.joinpath("鉴真基线测试", "视频").rglob("L0-real--06_office-p06.mp4"))
    cap = cv2.VideoCapture(str(vp))
    cap.set(cv2.CAP_PROP_POS_FRAMES, 300)
    ok, fr = cap.read()
    cap.release()
    if not ok:
        raise SystemExit(f"取不到样本帧：{vp}")
    h, _ = fr.shape[:2]
    rng = np.random.default_rng(0)
    return {
        "真人画面角落 320px": np.ascontiguousarray(fr[h - 320 : h, 0:320]),
        "平灰 128": np.full((240, 240, 3), 128, np.uint8),
        "白噪声": np.clip(rng.normal(128, 55, (240, 240, 3)), 0, 255).astype(np.uint8),
        "低幅噪声 σ3": np.clip(128 + rng.normal(0, 3, (240, 240, 3)), 0, 255).astype(np.uint8),
        "渐变": np.tile(np.linspace(40, 210, 240).astype(np.uint8)[None, :, None], (240, 1, 3)),
    }


def main() -> int:
    as_json = "--json" in sys.argv
    ok, msg = generated_head.autoload("enforce")
    if not ok:
        raise SystemExit(f"判定头加载失败：{msg}")
    det = FaceDet(score_thr=0.6)
    thr = float(generated_head.snapshot().get("thr") or 0.0)

    rows, failed = [], []
    for name, img in samples().items():
        boxes = det.detect(img) or []
        res = generated_head.analyze(img)
        score = res["score"]
        gated = "not_supported" if not boxes else res["state"]
        bad = []
        if boxes:
            bad.append("补丁内检出了脸")
        if score is None or score <= thr:
            bad.append(f"分数未过阈值（{score}），这组样本不能证明闸门必要")
        if gated != "not_supported":
            bad.append("闸门没拦住")
        if bad:
            failed.append(f"{name}: {'；'.join(bad)}")
        rows.append({"name": name, "px": int(min(img.shape[:2])), "inner_faces": len(boxes),
                     "score": score, "state_no_gate": res["state"], "state_gated": gated})

    if as_json:
        print(json.dumps({"thr": thr, "rows": rows, "failed": failed}, ensure_ascii=False, indent=1))
    else:
        print(f"阈值 {thr:.2f}｜判定头 {msg}")
        print(f"{'样本':<18}{'短边':>6}{'内检脸':>8}{'分数':>8}{'不加闸门':>12}{'加闸门':>14}")
        for r in rows:
            print(f"{r['name']:<18}{r['px']:>6}{r['inner_faces']:>8}"
                  f"{(format(r['score'], '+.2f') if r['score'] is not None else '--'):>8}"
                  f"{r['state_no_gate']:>12}{r['state_gated']:>14}")
        print()
        if failed:
            print("[FAIL]")
            for f in failed:
                print("  - " + f)
        else:
            print(f"[OK] 模式 A 闸门 {len(rows)}/{len(rows)} 全部拦住，且这 {len(rows)} 个样本不加闸门时都会越阈值");

    (OUT / "gate-modeA.json").write_text(
        json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
