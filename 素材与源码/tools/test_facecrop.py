"""facecrop.crop() 的框内/全图兜底契约。

背景（2026-12-04 4号 定位）：`crop(img, box)` 只在框内找脸，检不出就直接
`return None`，而模块注释写着"检不出就自己找一张最大的脸"——这一步没实现。
现场后果：主链路 `faces_too_small=0`（认为脸不小），复核却 94%~100% 空转，
日志全是上游 `code=2102 未检测到人脸`（0.02~0.09s 假快返回）。

这个用例就是钉住"框内失败必须回退全图"，避免以后再被改回去。
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import cv2  # noqa: E402

from server.core.facecrop import FaceCropper  # noqa: E402
from shared.imgio import imread  # noqa: E402

REF = ROOT / "out" / "face_ref.png"

_ok = 0
_fail: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    global _ok
    if cond:
        _ok += 1
        print(f"  [ok] {name}")
    else:
        _fail.append(name)
        print(f"  [FAIL] {name} {detail}")


def banner(text: str) -> None:
    print(f"\n=== {text} ===")


def make_canvas(ref: np.ndarray, xy=(520, 300), canvas=(900, 1400), bg=190) -> np.ndarray:
    """把参考脸贴到一块浅灰画布上，位置固定，用于验证"全图兜底"确实找到了它。"""
    h, w = ref.shape[:2]
    img = np.full((canvas[0], canvas[1], 3), bg, dtype=np.uint8)
    x, y = xy
    img[y:y + h, x:x + w] = ref
    return img


def main() -> None:
    if not REF.is_file():
        print(f"[SKIP] 缺夹具 {REF}")
        raise SystemExit(0)

    ref = imread(REF)
    if ref is None or ref.size == 0:
        print(f"[SKIP] 夹具读不出 {REF}")
        raise SystemExit(0)
    if ref.ndim == 2:
        ref = cv2.cvtColor(ref, cv2.COLOR_GRAY2BGR)

    c = FaceCropper(score_thr=0.6, out_size=224, margin=1.6)
    if not c.available:
        print(f"[SKIP] YuNet 不可用：{c.reason}")
        raise SystemExit(0)

    banner("1. 框给对：直接用框内那张脸")
    img = make_canvas(ref)
    x, y = 520, 300
    h, w = ref.shape[:2]
    got = c.detect(img)
    check("全图能检到脸", got is not None, str(got))
    if got:
        box = (got[0], got[1], got[2], got[3])
        patch = c.crop(img, box)
        check("框内裁剪成功", patch is not None and patch.shape[:2] == (224, 224), str(getattr(patch, "shape", None)))

    banner("2. 框给错（落在背景上）：必须回退全图，不能返回 None")
    bad_box = (60, 60, 120, 120)          # 左上角纯背景
    check("背景框内确实没有脸", c.detect(img, bad_box) is None, str(c.detect(img, bad_box)))
    patch2 = c.crop(img, bad_box)
    check("crop() 回退全图后仍拿到图", patch2 is not None and patch2.shape[:2] == (224, 224),
          str(getattr(patch2, "shape", None)))

    banner("3. 框部分越界：不抛异常，仍能兜底")
    edge_box = (-40, -30, 200, 200)
    try:
        patch3 = c.crop(img, edge_box)
        check("越界框不抛异常且拿到图", patch3 is not None, "None")
    except Exception as e:  # noqa: BLE001
        check("越界框不抛异常且拿到图", False, f"{type(e).__name__}: {e}")

    banner("4. 有没有脸：纯噪声必须返回 None（兜底不能凭空造一张）")
    noise = (np.random.default_rng(7).random((640, 960, 3)) * 255).astype(np.uint8)
    check("噪声图检不到脸", c.detect(noise) is None)
    check("噪声图 crop 为 None", c.crop(noise) is None)
    check("噪声图带框 crop 也为 None", c.crop(noise, (10, 10, 200, 200)) is None)

    banner("5. box=None 时等价于全图")
    patch5 = c.crop(img, None)
    check("box=None 拿到图", patch5 is not None and patch5.shape[:2] == (224, 224),
          str(getattr(patch5, "shape", None)))

    banner("6. 兜底找到的脸和框给对时是同一张（避免回退到别处的人脸）")
    if got:
        rect_fallback = c.detect(img, None)
        rect_inbox = c.detect(img, (got[0], got[1], got[2], got[3]))
        if rect_fallback and rect_inbox:
            ax, ay, aw, ah = rect_fallback
            bx, by, bw, bh = rect_inbox
            ix0, iy0 = max(ax, bx), max(ay, by)
            ix1 = min(ax + aw, bx + bw)
            iy1 = min(ay + ah, by + bh)
            inter = max(0, ix1 - ix0) * max(0, iy1 - iy0)
            union = aw * ah + bw * bh - inter
            iou = inter / union if union else 0.0
            # 比 IoU 而不是比像素：检测器在"300×200 的框"和"1400×900 的整图"上
            # 内部缩放不同，框心会差几个像素；只要还是同一张脸（IoU 高）就够。
            check("两条路径定位到同一张脸", iou > 0.85, f"IoU={iou:.3f}")

    print("\n" + "=" * 60)
    total = _ok + len(_fail)
    print(f"绿 {_ok} / 共 {total}" + (f"（失败：{', '.join(_fail)}）" if _fail else ""))
    raise SystemExit(0 if not _fail else 1)


if __name__ == "__main__":
    main()
