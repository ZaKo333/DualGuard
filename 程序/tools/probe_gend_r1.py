# -*- coding: utf-8 -*-
"""用 GenD（上游 cascade）给两类样本打分，看"拍屏"把 AI 判据削弱了多少。

对比设计（同一张 AI 人像）：
  数字原图   out/cmp_browser.png   浏览器里直接显示的图（无屏幕光路）
  拍屏       out/cmp_meeting.png   手机对着显示器拍、再经腾讯会议
另把用户录的 12 条 R1（手机拍屏、内容是 AI 人像）整段打分，看分布。

判据取上游返回的 `stages.light.per_frame` 的 p75（与我们复核器口径一致）。
"""
from __future__ import annotations

import base64
import json
import re
import sys
from pathlib import Path

import cv2
import numpy as np
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from client.facedet import FaceDet  # noqa: E402
from shared.imgio import imread  # noqa: E402
from tools.probe_screen_vs_digital import face_patch  # noqa: E402

URL = "http://127.0.0.1:20091/api/v1/detect/cascade"


def api_key() -> str:
    txt = (ROOT / "secrets.bat").read_text(encoding="gbk", errors="ignore")
    m = re.search(r'SHENYING_RECHECK_KEY=([^\s"]+)', txt)
    if not m:
        raise SystemExit("secrets.bat 里找不到 SHENYING_RECHECK_KEY")
    return m.group(1).strip().strip('"')


def score(frames: list[np.ndarray], key: str) -> float | None:
    """8 帧一组打一次 cascade，返回 per_frame 的 p75。"""
    payload = {"frames": [base64.b64encode(cv2.imencode(".jpg", f, [int(cv2.IMWRITE_JPEG_QUALITY), 92])[1]).decode()
                          for f in frames], "mode": "cascade"}
    req = urllib.request.Request(URL, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json", "X-API-Key": key})
    with urllib.request.urlopen(req, timeout=180) as rsp:
        data = json.loads(rsp.read().decode())
    stages = (data.get("data") or {}).get("stages") or {}
    per = []
    for name in ("light", "heavy"):
        per += list((stages.get(name) or {}).get("per_frame") or [])
    if not per:
        return None
    return float(np.percentile(per, 75))


def frames_of(path: Path, n: int = 8, fps: float = 2.0) -> list[np.ndarray]:
    det = FaceDet()
    cap = cv2.VideoCapture(str(path))
    src = cap.get(cv2.CAP_PROP_FPS) or 25.0
    step = max(1, int(round(src / fps)))
    out, i = [], 0
    while len(out) < n:
        ok, fr = cap.read()
        if not ok:
            break
        if i % step == 0:
            patch = face_patch(fr, det)
            if patch is not None:
                out.append(patch)
        i += 1
    cap.release()
    return out


def main() -> int:
    key = api_key()
    det = FaceDet()

    print("== 同一张 AI 人像：数字原图 vs 拍屏 ==")
    for tag, name in (("数字原图", "cmp_browser.png"), ("拍屏(经会议)", "cmp_meeting.png")):
        img = imread(ROOT / "out" / name)
        patch = face_patch(img, det) if img is not None else None
        if patch is None:
            print(f"{tag}: 读不到/没脸")
            continue
        p = score([patch] * 8, key)
        print(f"{tag:<14} p75={p:.4f}" if p is not None else f"{tag}: 上游无返回")

    print("\n== R1（手机拍屏，内容是 AI 人像）==")
    vals = []
    for p_ in sorted((ROOT.parent / "鉴真基线测试" / "视频" / "R1").glob("*.mp4")):
        fr = frames_of(p_)
        if not fr:
            print(f"{p_.stem[:12]}: 没取到脸")
            continue
        v = score(fr, key)
        if v is None:
            print(f"{p_.stem[:12]}: 上游无返回")
            continue
        vals.append(v)
        print(f"{p_.stem[:12]}  {len(fr)} 帧  p75={v:.4f}")
    if vals:
        print(f"\nR1 汇总 n={len(vals)}  中位 {np.median(vals):.4f}  "
              f"区间 {min(vals):.4f}~{max(vals):.4f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
