# -*- coding: utf-8 -*-
"""`server/core/recheck_dump.py` 的确定性测试（不需要上游、不需要真机）。

被测行为只有四条，但每条都能在图上看出来：
  1. 只对 2102 / "未检测到人脸" 落盘；超时、401、500 不落（否则样本目录全是噪声）。
  2. 落盘内容够复盘：原始补丁 + meta + 上游原话 + 归因。
  3. 归因能分三类：平灰/噪声 → A（没脸）；把人脸转 90° → B（脸横着）；正立人脸 → C。
  4. 配额与开关生效：默认关、开了也最多存 MAX 个。

跑：python tools/test_recheck_dump.py
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

from server.core import recheck_dump  # noqa: E402
from server.core.recheck import RecheckOutcome  # noqa: E402

FAILED: list[str] = []


def check(cond: bool, name: str) -> None:
    if cond:
        print(f"  ✓ {name}")
    else:
        print(f"  ✗ {name}")
        FAILED.append(name)


def make_patch(kind: str) -> bytes:
    """造一张补丁：face=真人的脸（用 out/face_ref.png 裁），flat=平灰，noise=白噪声。"""
    import cv2
    import numpy as np

    if kind == "flat":
        img = np.full((320, 320, 3), 128, np.uint8)
    elif kind == "noise":
        rng = np.random.default_rng(0)
        img = rng.integers(0, 256, (320, 320, 3), dtype=np.uint8)
    elif kind == "face90":
        img = cv2.rotate(_face_img(), cv2.ROTATE_90_CLOCKWISE)
    else:
        img = _face_img()
    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
    return buf.tobytes()


def _face_img():
    import cv2
    import numpy as np

    p = HERE / "out" / "face_ref.png"
    if p.exists():
        img = cv2.imdecode(np.fromfile(str(p), dtype=np.uint8), cv2.IMREAD_COLOR)
        if img is not None:
            h, w = img.shape[:2]
            side = min(h, w)
            img = img[(h - side) // 2:(h + side) // 2, (w - side) // 2:(w + side) // 2]
            return cv2.resize(img, (320, 320), interpolation=cv2.INTER_AREA)
    # 兜底：造一张有人脸特征的图（椭圆 + 两个眼点），保证 YuNet 至少有机会
    img = np.full((320, 320, 3), 200, np.uint8)
    cv2.ellipse(img, (160, 170), (70, 95), 0, 0, 360, (190, 170, 150), -1)
    cv2.circle(img, (130, 150), 10, (40, 40, 40), -1)
    cv2.circle(img, (190, 150), 10, (40, 40, 40), -1)
    return img


def job_with(frames: list[bytes], rid: int = 7) -> dict:
    return {"rid": rid, "frames": frames, "meta": {"frames": len(frames), "grade": 1},
            "session_id": "t", "spsl": None, "gen_like": None}


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="dump2102-"))
    os.environ["SHENYING_DUMP_2102_DIR"] = str(tmp)
    try:
        print("[1] 开关与筛选")
        os.environ.pop("SHENYING_DUMP_2102", None)
        check(not recheck_dump.enabled(), "默认关闭")
        miss = RecheckOutcome(backend="remote", frames=6, note="复核服务报错 code=2102 msg=未检测到人脸")
        timeout = RecheckOutcome(backend="remote", frames=6, note="复核调用失败：TimeoutError: timed out")
        auth = RecheckOutcome(backend="remote", frames=6, note="复核服务 HTTP 403: bad key")
        check(recheck_dump.is_face_miss(miss), "2102 算人脸未检出")
        check(not recheck_dump.is_face_miss(timeout), "超时不算（原因已明确）")
        check(not recheck_dump.is_face_miss(auth), "401/403 不算")
        check(recheck_dump.maybe_dump(job_with([make_patch("flat")]), miss, 1.0) is None,
              "开关关着时一个字节都不写")

        print("\n[2] 打开后落盘内容")
        os.environ["SHENYING_DUMP_2102"] = "1"
        os.environ["SHENYING_DUMP_2102_MAX"] = "40"
        frames = [make_patch("flat"), make_patch("noise")]
        d = recheck_dump.maybe_dump(job_with(frames), miss, 1.5)
        check(d is not None and d.exists(), "有 2102 就建目录")
        names = sorted(p.name for p in d.iterdir())
        check("outcome.json" in names, "写 outcome.json（上游原话）")
        check("meta.json" in names, "写 meta.json")
        check("verdict.json" in names, "写 verdict.json（归因）")
        check(all(f"frame_{i:02d}.jpg" in names for i in range(len(frames))),
              "原始补丁逐帧落盘")
        check((d / "frame_00.jpg").read_bytes() == frames[0], "落盘字节与送检字节一致")
        oc = json.loads((d / "outcome.json").read_text(encoding="utf-8"))
        check("2102" in oc["note"], "outcome 里保留了上游原话")

        print("\n[3] 归因三类")
        vf = json.loads((d / "verdict.json").read_text(encoding="utf-8"))
        check(vf["category"] == "A", "平灰+噪声 → A（没脸）")
        check(all(not f["face"] for f in vf["per_frame"]), "两类补丁都没检出人脸")

        d2 = recheck_dump.maybe_dump(job_with([make_patch("face")], rid=8), miss, 1.0)
        v2 = json.loads((d2 / "verdict.json").read_text(encoding="utf-8"))
        face_frames = sum(1 for f in v2["per_frame"] if f["face"])
        check(face_frames == 1, "真人补丁能被我们自己检出来（不然归因全是 A）")
        check(v2["category"] in {"B", "C"}, "有脸但上游不认 → B 或 C，不会是 A")

        d3 = recheck_dump.maybe_dump(job_with([make_patch("face90")], rid=9), miss, 1.0)
        v3 = json.loads((d3 / "verdict.json").read_text(encoding="utf-8"))
        rot = [f.get("picked_rotation") for f in v3["per_frame"] for _ in [0] if f["face"]]
        check(v3["category"] in {"B", "C"}, "横躺的脸 → B 或 C 之间（不能是 A=没脸）")
        # 这条是**实测得到的事实**，不是设计意图：我们自己的 YuNet 对 90° 旋转的脸
        # 直接就能检出（picked_rotation=0），所以它会落在 C。换句话说
        # 「B 脸横着」这一档在真实样本里会很少——真正对朝向敏感的是上游那个检测器，
        # 不是我们这个。留两个断言把这件事钉住，免得以后有人以为 B 是主因。
        det0 = v3["per_frame"][0]["rotations"].get("0")
        check(det0 is not None, "我们对 90° 旋转的脸在「不旋转」这一档就能检出（故归 C）")
        check(bool(rot) and rot[0] == 0, "picked_rotation=0 → 归 C（框错位/上游挑剔）")

        print("\n[4] 配额")
        os.environ["SHENYING_DUMP_2102_MAX"] = str(recheck_dump._BUDGET.saved)
        check(recheck_dump.maybe_dump(job_with([make_patch("flat")], rid=99), miss, 0.2) is None,
              "到配额就停（不写第 N+1 个）")
        check(len([p for p in tmp.iterdir() if p.is_dir()]) == 3, "目录里正好 3 个样本")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        os.environ.pop("SHENYING_DUMP_2102", None)
        os.environ.pop("SHENYING_DUMP_2102_DIR", None)
        os.environ.pop("SHENYING_DUMP_2102_MAX", None)

    print()
    if FAILED:
        print(f"[FAIL] {len(FAILED)} 条：{FAILED}")
        return 1
    print("[OK] 全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
