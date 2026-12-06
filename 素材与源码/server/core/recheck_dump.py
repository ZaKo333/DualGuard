# -*- coding: utf-8 -*-
"""2102 失败样本落盘：把"上游说没检测到人脸"的那一批原样存下来，再自动归因。

## 为什么需要它

12-02 那天 `faces_no_result 289`，界面上就是一片"等待复核"。事后回看，能给出的
解释只有三种，但当时**一张图都没留**，只能靠猜：

| 类别 | 现象 | 该怎么修 |
|---|---|---|
| A 没脸 | 送去的补丁里真没有人脸（框错位到背景、画面切走） | 上游没错，该在客户端侧挡 |
| B 脸横着 | 人脸在画面里是 90°/270°，上游只认正立 | 客户端 _vote_orientation 漏投 |
| C 框错位 | 有脸、也不是横的，但框偏了/太小/被手挡 | 调 ROI 或加"补丁内再检脸" |

这份代码只做两件事：**落盘**（原始 JPEG + meta + 上游原话）与**归因**（自己拿
YuNet 在补丁上检一次脸，四朝向都试，把结果写成 A/B/C）。落盘本身要能解释"为什么
这一批失败"，所以除原始帧外还存一张我们自己裁的 224 方图——那张图就是"如果换我们
去裁，上游会看到什么"。

## 开关

    SHENYING_DUMP_2102=1        打开（默认关；生产安静，排查时开）
    SHENYING_DUMP_2102_DIR=...  落盘根目录（默认 `<项目>/_对话与产物/recheck_dump`）
    SHENYING_DUMP_2102_MAX=120  本次进程最多存多少个样本（防刷盘；默认 120）

配额是 2号 2026-12-06 拍板时从 40 提到 120 的：一晚上真跑起来 40 张看不出分布。
只存补丁图 + meta，不存整帧、不存音频——赛后当晚就要分析完，别留成垃圾。

## 落盘结构

    recheck_dump/20261206-193012-rid143/
        outcome.json    上游原话 / 延迟 / verdict / 记账字段
        meta.json       送检时的 meta（帧数、grade、会话）
        frame_00.jpg …  实际送上去的原始补丁（原样字节）
        crop_00.jpg …   我们自己用 FaceCropper 裁的 224（能裁出来才写）
        verdict.json    归因结果：A/B/C + 四朝向检出情况

`tools/recheck_dump_report.py` 会把所有样本按类别汇总，用来回答
"这 23% 无结论里，多少是没脸、多少是横着、多少是框错位"。
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any


def _root() -> Path:
    env = os.getenv("SHENYING_DUMP_2102_DIR")
    if env:
        return Path(env)
    here = Path(__file__).resolve().parents[2]      # 素材与源码/
    return here.parent / "_对话与产物" / "recheck_dump"


def enabled() -> bool:
    return os.getenv("SHENYING_DUMP_2102", "").strip() in {"1", "true", "yes", "on"}


def is_face_miss(outcome: Any) -> bool:
    """这一轮是不是"上游没检测到人脸"。

    只认 2102 与那句中文原话。**不把超时/401/500 混进来**——那几类原因明确，
    不需要看图，混进来只会把样本目录塞满噪声。
    """
    note = str(getattr(outcome, "note", "") or "")
    if "2102" in note:
        return True
    return "未检测到人脸" in note


class _Budget:
    """进程级配额：排查时开一晚上，别把盘写满。"""

    def __init__(self) -> None:
        self.saved = 0

    def take(self) -> bool:
        cap = int(os.getenv("SHENYING_DUMP_2102_MAX", "120") or 120)
        if self.saved >= cap:
            return False
        self.saved += 1
        return True


_BUDGET = _Budget()


def _decode(jpeg: bytes):
    import cv2
    import numpy as np

    arr = np.frombuffer(jpeg, dtype=np.uint8)
    return cv2.imdecode(arr, cv2.IMREAD_COLOR)


def _classify(img) -> dict:
    """在补丁上找脸，四朝向都试。返回归因类别与细节。"""
    out: dict[str, Any] = {"face": False, "rotations": {}, "picked_rotation": None,
                           "face_box": None, "crop_ok": False, "category": "C"}
    try:
        from .facecrop import FaceCropper            # 包内
    except Exception:                                # noqa: BLE001
        try:
            from server.core.facecrop import FaceCropper  # 脚本方式
        except Exception:                            # noqa: BLE001
            return out
    if img is None:
        out["category"] = "A"
        out["reason"] = "补丁解不出来"
        return out

    cropper = FaceCropper(score_thr=0.6, out_size=224, margin=1.6)
    upright = None
    for deg, rot in ((0, None), (90, 2), (180, 1), (270, 3)):
        im = img if rot is None else __import__("cv2").rotate(img, rot)
        try:
            rect = cropper.detect(im, None, try_rotations=False)
        except Exception:                            # noqa: BLE001
            rect = None
        out["rotations"][str(deg)] = list(rect) if rect else None
        if rect and not upright:
            upright = (deg, im, rect)
    if not upright:
        out["category"] = "A"
        out["reason"] = "四个朝向都没检出人脸"
        return out
    deg, im, rect = upright
    out.update(face=True, picked_rotation=deg, face_box=list(rect))
    out["category"] = "B" if deg else "C"
    out["reason"] = (f"人脸在补丁里是 {deg}°" if deg else "正立且检出，上游却说不认")
    try:
        crop = cropper.crop(im, rect)
        if crop is not None:
            out["crop_ok"] = True
            out["_crop"] = crop
    except Exception:                                # noqa: BLE001
        pass
    return out


def maybe_dump(job: dict, outcome: Any, elapsed_s: float) -> Path | None:
    """失败就落盘。返回目录（没落则 None）。

    调用点在 `Rechecker._on_result`（事件循环线程）；写盘只有几百 KB，
    而且是失败才写，不会拖慢主链路。真要更保险可挪到 to_thread，暂不做——
    把复杂度留给"每批都写"的将来。
    """
    if not enabled() or not is_face_miss(outcome):
        return None
    if not _BUDGET.take():
        return None

    frames = list(job.get("frames") or [])
    stamp = time.strftime("%Y%m%d-%H%M%S")
    d = _root() / f"{stamp}-rid{job.get('rid')}"
    try:
        d.mkdir(parents=True, exist_ok=True)
    except Exception:                                # noqa: BLE001
        return None

    verdicts = []
    for i, jpeg in enumerate(frames):
        (d / f"frame_{i:02d}.jpg").write_bytes(jpeg)
        img = _decode(jpeg)
        v = _classify(img)
        crop = v.pop("_crop", None)
        if crop is not None:
            try:
                import cv2

                ok, buf = cv2.imencode(".jpg", crop, [int(cv2.IMWRITE_JPEG_QUALITY), 90])
                if ok:
                    (d / f"crop_{i:02d}.jpg").write_bytes(buf.tobytes())
            except Exception:                        # noqa: BLE001
                pass
        v["frame"] = i
        verdicts.append(v)

    cats = [v["category"] for v in verdicts]
    overall = "A" if cats.count("A") > len(cats) / 2 else (
        "B" if cats.count("B") > len(cats) / 2 else "C")

    (d / "outcome.json").write_text(json.dumps({
        "note": getattr(outcome, "note", ""),
        "verdict": getattr(outcome, "verdict", None),
        "backend": getattr(outcome, "backend", None),
        "latency_ms": getattr(outcome, "latency_ms", None),
        "elapsed_s": round(elapsed_s, 3),
        "frames": len(frames),
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    (d / "meta.json").write_text(json.dumps(job.get("meta") or {}, ensure_ascii=False,
                                            indent=2, default=str), encoding="utf-8")
    (d / "verdict.json").write_text(json.dumps({
        "category": overall,
        "per_frame": verdicts,
        "legend": {"A": "没脸", "B": "脸横着", "C": "框错位/其他"},
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[dump2102] 已存 {d.name} → 类别 {overall}"
          f"（A/B/C 帧数 {cats.count('A')}/{cats.count('B')}/{cats.count('C')}）", flush=True)
    return d
