"""离线验证"人脸大小 × 运动能量"择优是否真的选对有脸的格子。

为什么需要这个：真机上候选框一旦为空，你分不清是算法坏了还是画面真的没人，
而"选错格"和"选对格"在数字上都可能得到合理的 score。这里用合成帧把两种情形
钉死：

  用例 A：左边一格疯狂滚动文字（运动能量最大、没有脸），右边一格是真人照片
          （轻微抖动）→ 必须选右边。
  用例 B：两格都在动但都没有脸 → 退回纯运动打分，选动得多的那格（这是
          "对面还没开摄像头"时的期望行为）。

真人照片直接从真实会议抓帧里裁，别用画的假脸——Haar 对假脸的反应没有参考价值。

用法：
    python tools/test_roi_pick.py
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from client.roi import MeetingRoiFinder, _iou
from shared.imgio import imread, imwrite

OUT_DIR = Path(__file__).resolve().parent.parent / "out"
FACE_SRC = OUT_DIR / "face_ref.png"        # 真人半身照（从真实抓帧里裁出来的）
CANVAS = (1022, 719)                        # 与会话窗口同尺寸，贴近真机


def load_face() -> np.ndarray | None:
    """读真人照片。

    早先这里直接从 `out/cap_01.png` 按比例裁，结果 probe_capture 一次运行把它覆盖成
    别的窗口画面，用例就静默退化成"没有脸"。素材单独存一份，别人怎么跑工具都弄不坏它。
    """
    if not FACE_SRC.exists():
        return None
    img = imread(FACE_SRC)
    return img if img is not None and img.size else None


def make_frame(face: np.ndarray | None, tick: int, moving_left: bool = True,
               size: tuple[int, int] = CANVAS) -> np.ndarray:
    """拼一帧 2 格的合成会议画面。"""
    W, H = size
    frame = np.full((H, W, 3), 28, np.uint8)
    # 顶栏，模拟会议工具栏
    frame[0:48, :] = (40, 44, 50)

    # 左格：滚动条纹 + 文字块（运动能量很高，但没有脸）
    lx, ly, lw, lh = 80, 120, 400, 460
    if moving_left:
        off = (tick * 37) % 120
        for y in range(ly, ly + lh, 24):
            frame[y:y + 12, lx:lx + lw] = (60 + off % 90, 70, 90)
        frame[ly + 160 + off % 60:ly + 240 + off % 60, lx + 40:lx + 340] = (200, 200, 210)

    # 右格：真人照片 + 轻微抖动（真实摄像头画面本来就有噪声和微动）
    if face is not None:
        fh, fw = face.shape[:2]
        dx = 2 if tick % 2 else -2
        dy = 1 if tick % 3 else -1
        rx, ry = 560 + dx, 120 + dy
        frame[ry:ry + fh, rx:rx + fw] = face[:min(fh, H - ry), :min(fw, W - rx)]
    return frame


def run_case(name: str, face: np.ndarray | None, want_left: bool) -> bool:
    finder = MeetingRoiFinder(need_stable=2)
    box = None
    frames = []
    for i in range(10):
        fr = make_frame(face, i)
        frames.append(fr)
        box = finder.update(fr)
    if box is None:
        print(f"[FAIL] {name}：10 帧后仍未收敛")
        return False

    chosen_left = box.x < CANVAS[0] // 2
    ok = (chosen_left == want_left)
    print(f"[{'PASS' if ok else 'FAIL'}] {name}：选中 {box} score={box.score:.3f} "
          f"faces={box.faces}，期望 {'左' if want_left else '右'}格")
    scored = getattr(finder, "_last_scores", [])
    scale = finder._scale or 1.0
    for s, r in scored[:4]:
        # 候选是"工作坐标"（缩放后的），换回原图再判左右，否则会把右格标成左格
        side = "左" if (r[0] / scale) < CANVAS[0] // 2 else "右"
        print(f"        {side}格 {r[2]}x{r[3]} score={s:.3f}")
    imwrite(OUT_DIR / f"roi_case_{'left' if want_left else 'right'}.png", frames[-1])
    return ok


def main() -> int:
    face = load_face()
    if face is None:
        print(f"[WARN] 找不到 {FACE_SRC}，用例 A 用纯合成块代替（结论仅供参考）")
        face = None

    results = []
    # 用例 A：有脸的一格必须赢过运动更猛的无脸格
    results.append(run_case("A 左格狂动无脸 vs 右格有人脸", face, want_left=False))
    # 用例 B：两格都没脸 → 按运动能量选（这里只留左格在动）
    results.append(run_case("B 只有左格在动、无脸", None, want_left=True))

    print()
    if all(results):
        print("[PASS] 择优逻辑符合预期")
        return 0
    print(f"[FAIL] {results.count(False)} 个用例不通过")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
