"""诊断：复核器为什么全报 2102（未检测到人脸）。

2026-12-03 真机现象：`recheck {runs 24, ok 0, invalid 24}`，每轮都是
`code=2102 未检测到人脸`（15~32ms 就返回，是上游直接拒收）。而脸有 144~157px
时 `ok 5/5`，掉到 101~117px 就全灭。

`server/core/facecrop.py::FaceCropper.crop()` 的做法是：按 margin 裁方形 →
`cv2.resize(...INTER_CUBIC)` 到 224。放大不产生细节，上游检测器就不认。

本脚本拿同一帧做两件事：
  1) 把整帧缩放到"模拟不同人脸尺寸"，看 2102 从多大开始出现；
  2) 每个尺寸再比五种送检前处理，看哪种能把分救回来：
     A 现状 margin1.6→224  B margin1.25→224  C B+USM(σ1.2,0.8)
     D 448→224（两段缩放） E 整块 ROI→224（对照，通常更差）

用法：
    python tools\\probe_recheck_crop.py --video ..\\鉴真基线测试\\视频\\B\\B-real--04_mid-b04.mp4 --scales 105,120,160
    python tools\\probe_recheck_crop.py --hwnd 920554 --scales 105
"""
from __future__ import annotations

import argparse
import base64
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import cv2                                          # noqa: E402
import numpy as np                                  # noqa: E402

from server.core.facecrop import FaceCropper        # noqa: E402


def read_key() -> str:
    for line in (ROOT / "secrets.bat").read_text(encoding="gbk", errors="ignore").splitlines():
        line = line.strip()
        if line.lower().startswith("set ") and "SHENYING_RECHECK_KEY" in line:
            return line.split("=", 1)[1].strip().strip('"')
    raise SystemExit("secrets.bat 里没有 SHENYING_RECHECK_KEY")


def post(jpeg: bytes, key: str, url: str) -> tuple[int, dict]:
    body = json.dumps({"frames": [base64.b64encode(jpeg).decode()], "mode": "cascade"}).encode()
    req = urllib.request.Request(url, data=body, headers={
        "Content-Type": "application/json", "X-API-Key": key})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode() or "{}")


def grab(hwnd: int) -> np.ndarray:
    from windows_capture import WindowsCapture
    frames: list[np.ndarray] = []
    cap = WindowsCapture(window_hwnd=int(hwnd), cursor_capture=False,
                         draw_border=False, minimum_update_interval=200)

    @cap.event
    def on_frame_arrived(frame, control):  # noqa: ANN001
        buf = frame.frame_buffer
        if buf is None or buf.size == 0:
            return
        frames.append(np.ascontiguousarray(buf[:, :, :3]))
        if len(frames) >= 3:
            control.stop()

    @cap.event
    def on_closed():
        pass

    cap.start()
    if not frames:
        raise SystemExit("抓不到帧")
    return frames[-1]


def grab_video(path: Path, skip: int = 60) -> np.ndarray:
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        raise SystemExit(f"打不开视频 {path}")
    frame = None
    for _ in range(skip):
        ok, frame = cap.read()
        if not ok:
            break
    cap.release()
    if frame is None:
        raise SystemExit("视频里读不到帧")
    return frame


def usm(bgr: np.ndarray, sigma: float = 1.2, amount: float = 0.8) -> np.ndarray:
    blur = cv2.GaussianBlur(bgr, (0, 0), sigma)
    return cv2.addWeighted(bgr, 1 + amount, blur, -amount, 0)


def jpg(bgr: np.ndarray, q: int = 92) -> bytes:
    ok, buf = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), q])
    if not ok:
        raise SystemExit("JPEG 编码失败")
    return buf.tobytes()


def variants(img: np.ndarray) -> list[tuple[str, bytes]]:
    out: list[tuple[str, bytes]] = []
    a = FaceCropper(margin=1.6).crop(img)
    if a is not None:
        out.append(("A 1.6→224", jpg(a)))
    b = FaceCropper(margin=1.25).crop(img)
    if b is not None:
        out.append(("B 1.25→224", jpg(b)))
        out.append(("C 1.25+USM", jpg(usm(b))))
    big = FaceCropper(margin=1.25, out_size=448).crop(img)
    if big is not None:
        out.append(("D 448→224", jpg(cv2.resize(big, (224, 224), cv2.INTER_AREA))))
    short = min(img.shape[:2])
    if short > 0:
        s = max(1.0, 224 / short)
        roi = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_CUBIC)
        out.append(("E ROI→224", jpg(roi)))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hwnd", type=int)
    ap.add_argument("--video", type=Path)
    ap.add_argument("--scales", default="", help="逗号分隔的人脸短边目标（如 105,120,140）")
    ap.add_argument("--url", default="http://127.0.0.1:20091/api/v1/detect/cascade")
    args = ap.parse_args()
    if not args.hwnd and not args.video:
        ap.error("要么 --hwnd，要么 --video")

    key = read_key()
    img = grab(args.hwnd) if args.hwnd else grab_video(args.video)
    print(f"帧 {img.shape[1]}x{img.shape[0]} 均值 {img.mean():.1f}")

    rect = FaceCropper().detect(img)
    if rect is None:
        print("[FAIL] 这一帧里没检出脸")
        return 2
    base_px = min(rect[2], rect[3])
    print(f"原脸 ({rect[0]},{rect[1]},{rect[2]},{rect[3]}) 短边 {base_px}px\n")

    scales = [float(s) for s in args.scales.split(",") if s.strip()] or [0.0]
    for target in scales:
        if target and base_px > 0:
            k = target / base_px
            sim = cv2.resize(img, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
            print(f"--- 模拟人脸 {target:.0f}px（整帧 ×{k:.2f}）")
        else:
            sim = img
            print("--- 原始尺寸")

        r2 = FaceCropper().detect(sim)
        print(f"    缩放后检出脸 {min(r2[2], r2[3]) if r2 else 0}px")
        for name, data in variants(sim):
            status, resp = post(data, key, args.url)
            code = resp.get("code")
            stages = ((resp.get("data") or {}).get("stages") or {})
            per = []
            for st in ("heavy", "light"):
                per += list((stages.get(st) or {}).get("per_frame") or [])
            p = round(float(np.median(per)), 4) if per else None
            print(f"    {name:<12} HTTP {status} code={code} p={p}")
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
