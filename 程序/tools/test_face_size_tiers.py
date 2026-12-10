"""人脸尺寸两档门槛的回归（90px 可判 / 90~159 偏小 / <90 不可靠）。

背景：原先 SMALL_FACE_PX=160，真实会议里大量帧被整段判"未评估"，用户看到的是
"什么都没测"。2026-11-30 把门槛降到 90，并对 90~159 加一档"偏小"提示——
本文件锁住这三件事，避免以后又被人顺手改回去。

用法：python tools/test_face_size_tiers.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

from server.core import session as S  # noqa: E402
from server.core.degradation import estimate  # noqa: E402

ok_count = 0
fail: list[str] = []


def check(cond: bool, name: str, detail: str = "") -> None:
    global ok_count
    if cond:
        ok_count += 1
        print(f"  [PASS] {name}" + (f"  {detail}" if detail else ""))
    else:
        fail.append(name)
        print(f"  [FAIL] {name}  {detail}")


def main() -> int:
    print("== 常量 ==")
    check(S.SMALL_FACE_PX == 90, "SMALL_FACE_PX = 90", f"实际 {S.SMALL_FACE_PX}")
    check(S.TINY_FACE_PX == 160, "TINY_FACE_PX = 160", f"实际 {S.TINY_FACE_PX}")

    print("== _face_region 的尺寸口径（量整块补丁，尺寸用真实人脸短边）==")
    img = np.zeros((400, 400, 3), np.uint8)
    # 2026-11-30 改口径：不再抠人脸框只量脸皮（那样真人一律被判"重度平滑"）。
    # 现在返回"上传的整块补丁"，尺寸取 meta.face_px。
    got = S.Session._face_region(img, {"face_px": 100, "face_box": [10, 10, 100, 100]})
    check(got is not None and got[0] is img and got[1] == 100,
          "100px 的脸照常出结论，且量整块补丁", f"{None if got is None else got[1]}")

    # 90px：等于门槛仍算有效（用 < 判断，边界不含）
    got90 = S.Session._face_region(img, {"face_px": 90, "face_box": [10, 10, 90, 90]})
    check(got90 is not None and got90[1] == 90, "90px 恰好等于门槛，仍然有效",
          f"{None if got90 is None else got90[1]}")

    # 80px：低于门槛，返回 None（服务端据此标"未评估"）
    got80 = S.Session._face_region(img, {"face_px": 80, "face_box": [10, 10, 80, 80]})
    check(got80 is None, "80px 低于门槛，返回 None（不假装能测）")

    # 没有 face_px 时退回图像短边，不该崩
    got_no_box = S.Session._face_region(img, {})
    check(got_no_box is not None and got_no_box[0] is img, "缺 face_px 时退回整图短边",
          f"{None if got_no_box is None else got_no_box[1]}")

    print("== 退化估计在 90px 也能出结论 ==")
    face = (np.random.default_rng(0).random((90, 90, 3)) * 255).astype(np.uint8)
    est = estimate(face, 90)
    check(isinstance(est.get("grade"), int) and est["grade"] >= 0,
          "90px 人脸能给出档位（不再是 -1/未评估）", f"grade={est.get('grade')}")
    check(est.get("face_px") == 90, "结果里带上 face_px", f"{est.get('face_px')}")

    print()
    total = ok_count + len(fail)
    print(f"== {ok_count}/{total} PASS ==")
    if fail:
        print("失败项：" + "、".join(fail))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
