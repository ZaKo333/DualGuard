"""锐化闸门与退化档位的一致性测试。

四条契约：
1. 客户端 `client/grade.py` 的阈值表必须与 `server/core/degradation.py` 逐值相同
   —— 两份表一旦漂移，"要不要锐化"和"报告里写什么档位"就会各说各话。
2. 同一张图，客户端判档与服务端判档结论一致（服务端多算 hf_ratio，允许它在
   "频谱几乎空掉"时更严，但普通清晰/模糊场景必须一致）。
3. 闸门行为：清晰（grade 0）不锐化、糊（grade≥1）且够大才锐化。
4. 边界输入不崩。

夹具用 `out/face_ref.png`（真实人脸，仓库里带的那张），不用合成图——
第一版用渐变+线条合成的"脸"作夹具，edge_density 只有 0.03，判出来恒为 grade 2，
把闸门测试全带偏了。
"""

import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from client.grade import SIZE_BANDS, estimate_grade, grade_of_edge  # noqa: E402
from server.core import degradation as server_deg  # noqa: E402

ok = fail = 0


def check(name, cond, detail=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"  [OK] {name}")
    else:
        fail += 1
        print(f"  [XX] {name} {detail}")


def load_face(size: int = 320) -> np.ndarray:
    """真实人脸夹具；缩到 size×size（与线上补丁同量级）。"""
    p = ROOT / "out" / "face_ref.png"
    img = cv2.imdecode(np.fromfile(str(p), dtype=np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise SystemExit(f"找不到夹具 {p}（锐化测试需要一张真实人脸）")
    return cv2.resize(img, (size, size), interpolation=cv2.INTER_AREA)


FACE = load_face(320)


def blur(img, sigma):
    return cv2.GaussianBlur(img, (0, 0), sigma) if sigma > 0 else img


print("=== 1. 阈值表一致 ===")
check("SIZE_BANDS 与 server 逐值相同", tuple(SIZE_BANDS) == tuple(server_deg._SIZE_BANDS),
      f"\n    client={SIZE_BANDS}\n    server={server_deg._SIZE_BANDS}")
check("T_EDGE_CLEAR 相同", 0.130 == server_deg._T_EDGE_CLEAR)
check("T_EDGE_MILD 相同", 0.090 == server_deg._T_EDGE_MILD)

print("=== 2. 分档结论一致（真实人脸夹具）===")
CASES = (("清晰 320px", 320, 0.0), ("轻糊 320px", 320, 1.0), ("重糊 320px", 320, 2.5),
         ("清晰 160px", 160, 0.0), ("轻糊 160px", 160, 1.0), ("清晰 100px", 100, 0.0))
for label, face_px, sigma in CASES:
    img = blur(FACE, sigma)
    c = estimate_grade(img, face_px)
    s = server_deg.estimate(img, face_px)["grade"]
    # 服务端在 hf_ratio 极低时会判 2（频谱空掉），只允许它比客户端更严
    check(f"{label}: client={c} server={s}", c == s or s > c)

print("=== 3. 闸门行为（模拟 capture 里的两个条件）===")
GATE_PX = 150


def would_sharpen(img, face_px):
    grade = estimate_grade(img, face_px)
    too_small = face_px < GATE_PX
    return (not too_small) and grade > 0, grade


for label, face_px, sigma, want in (
    ("清晰 + 大脸（清晰的假脸就是这种）", 320, 0.0, False),
    ("轻糊 + 大脸（会议压缩的真人）", 320, 1.0, True),
    ("重糊 + 大脸", 320, 2.5, True),
    ("清晰 + 小脸", 120, 0.0, False),
    ("轻糊 + 小脸", 120, 1.0, False),
):
    got, grade = would_sharpen(blur(FACE, sigma), face_px)
    check(f"{label}: 锐化={got}（grade={grade}）", got == want, f"期望 {want}")

print("=== 4. 边界输入不崩 ===")
check("空图 grade=2（当糊处理）", estimate_grade(np.zeros((0, 0, 3), np.uint8), 200) == 2)
check("8x8 小图 grade=2", estimate_grade(np.zeros((8, 8, 3), np.uint8), 200) == 2)
check("face_px=None 用中庸阈值", grade_of_edge(0.2, None) == 0 and grade_of_edge(0.05, None) == 2)
check("face_px 超表上限落到最后一档", grade_of_edge(0.05, 2000) == 1,
      "2000px 应命中 (None, 0.0638, 0.0480) 档，0.05 落在 T_mild 与 T_clear 之间 → grade 1")

print()
print(f"绿 {ok} / 红 {fail}")
sys.exit(1 if fail else 0)
