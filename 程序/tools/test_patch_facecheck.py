"""T13 模式 A 闸门：补丁里"根本没有脸"时不许下结论。

3号 的对照组（`结果\验收\gate-modeA.json`）用的是真实素材；这里把它复刻成
可重复的合成样本，锁住我们服务端那一步的行为：

| 补丁 | 期望 | 备注 |
|---|---|---|
| 平灰 128 | 无脸 | 判定头给 +5.51（过阈值） |
| 白噪声 | 无脸 | +4.57 |
| 低幅噪声 σ3 | 无脸 | +6.67 |
| 渐变 | 无脸 | +6.54 |
| 真实人脸补丁 | 有脸 | 不能误挡 |

只试正立（`try_rotations=False`）：这里判的是"存在性"，四朝向轮转会显著抬高
把噪声框成脸的概率。

跑法：python tools/test_patch_facecheck.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.core.session import Session  # noqa: E402

CASES = []
FAILED = []


def check(name: str, cond: bool, detail: str = "") -> None:
    CASES.append(name)
    if cond:
        print(f"[ OK ] {name}")
    else:
        FAILED.append(name)
        print(f"[FAIL] {name} {detail}")


def main() -> int:
    rng = np.random.default_rng(20261205)

    flat = np.full((320, 320, 3), 128, np.uint8)
    white = rng.integers(0, 256, (320, 320, 3), dtype=np.uint8)
    low = np.clip(128 + rng.normal(0, 3, (320, 320, 3)), 0, 255).astype(np.uint8)
    ramp = np.tile(np.linspace(0, 255, 320, dtype=np.uint8), (320, 1))
    grad = np.dstack([ramp, ramp, ramp])  # 三通道灰度渐变（BGR 同值）

    # 真人补丁：用仓库里的夹具（out/face_ref.png 实际是 190x555 的竖版半身照）
    face_path = ROOT / "out" / "face_ref.png"
    has_face_sample = None
    if face_path.exists():
        img = cv2.imdecode(np.fromfile(str(face_path), dtype=np.uint8), cv2.IMREAD_COLOR)
        if img is not None:
            h, w = img.shape[:2]
            side = min(h, w)
            y0, x0 = (h - side) // 2, (w - side) // 2
            has_face_sample = cv2.resize(img[y0:y0 + side, x0:x0 + side], (320, 320))

    check("平灰 → 无脸", Session._patch_has_face(flat) is False)
    check("白噪声 → 无脸", Session._patch_has_face(white) is False)
    check("低幅噪声 σ3 → 无脸", Session._patch_has_face(low) is False)
    check("渐变 → 无脸", Session._patch_has_face(grad) is False)

    if has_face_sample is None:
        check("真人补丁夹具缺失（out/face_ref.png）", False)
    else:
        check("真人补丁 → 有脸（不能误挡）", Session._patch_has_face(has_face_sample) is True)

    # 空图不应该抛异常
    try:
        got = Session._patch_has_face(np.zeros((0, 0, 3), np.uint8))
        check("空图不抛异常且判无脸", got is False)
    except Exception as exc:  # noqa: BLE001
        check("空图不抛异常且判无脸", False, f"→ {type(exc).__name__}: {exc}")

    total = len(CASES)
    bad = len(FAILED)
    print()
    print("=" * 62)
    if bad:
        print(f"失败 {bad} / 共 {total}：{', '.join(FAILED)}")
        return 1
    print(f"全部通过 {total}/{total}：补丁无脸闸门已生效（模式 A）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
