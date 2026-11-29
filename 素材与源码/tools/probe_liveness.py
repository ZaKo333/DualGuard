"""用屏幕上的照片测隔壁的活体服务：它会不会被"翻拍/回放"骗过去。

思路：真实活体要求眨眼、张嘴、转头。屏幕上放的照片做不出这些动作，
所以正确行为是**每一段都判失败**（code=2103，未检出动作）。
如果它能"通过"，说明活体形同虚设；如果它每段都失败并要求重做，说明在正常工作。

再补一个 2d 单帧模式：把照片直接怼上去，也应判非活体。

用法：
    python tools\\probe_liveness.py --title "SY-FACE" --frames 20
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import cv2

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# 一张照片在屏幕上是静止的：整个挑战用同一个裁剪框，避免每帧各自检测导致框跳动
_FACE_BOX: tuple[int, int, int, int] | None = None


def post(url: str, key: str, payload: dict, timeout: float = 60.0) -> dict:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Content-Type": "application/json", "X-API-Key": key})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return {"code": e.code, "msg": e.read().decode("utf-8", "replace")[:200], "data": None}


def capture_frames(hwnd: int, n: int, interval_s: float = 0.08) -> list[str]:
    """从窗口连拍 n 帧，返回 JPEG base64 列表（已裁成人脸特写）。"""
    from windows_capture import WindowsCapture

    raw: list = []
    done = threading.Event()

    cap = WindowsCapture(cursor_capture=False, draw_border=False, window_hwnd=hwnd,
                         minimum_update_interval=40)

    @cap.event
    def on_frame_arrived(frame, capture_control):  # noqa: ANN001
        raw.append(frame.frame_buffer[:, :, :3].copy())
        if len(raw) >= n:
            capture_control.stop()
            done.set()

    @cap.event
    def on_closed():  # noqa: ANN001
        # windows-capture 要求注册这个回调，否则 start() 直接抛
        # RuntimeError: on_closed Event Handler Is Not Set
        done.set()

    t = threading.Thread(target=cap.start, daemon=True)
    t.start()
    t0 = time.perf_counter()
    while not done.is_set() and time.perf_counter() - t0 < n * interval_s + 8.0:
        time.sleep(0.05)

    if not raw:
        return []
    raw = [crop_face(f, raw[0]) for f in raw]
    out = []
    for bgr in raw:
        ok, buf = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
        if ok:
            out.append(base64.b64encode(buf.tobytes()).decode("ascii"))
    return out


def crop_face(img, ref=None, margin: float = 2.4, out_size: int = 384):
    """把画面裁到人脸特写并放大，模拟"正对摄像头"的自拍视角。

    两级原因：
    1. 整窗截图里脸只占一小块（1024x751 的窗口里脸约 140px 高），对方的检测器在
       内部降采样后直接看不到脸，判定为"有效人脸帧过少(0/20)"；
    2. 对方要的是贴近摄像头的人脸画面，所以裁出人脸后还要缩放到固定边长，
       让脸的高度稳定在 200px 以上，避免"同一张脸、只因离得远"就被拒。
    用第一帧检测到的框给所有帧用同一个裁剪区（照片在屏幕上是静止的）。
    """
    from client.facedet import FaceDet

    global _FACE_BOX
    box = _FACE_BOX
    if box is None:
        det = FaceDet()
        faces = det.detect(ref if ref is not None else img)
        if not faces:
            return img
        x, y, w, h = max(faces, key=lambda f: f[2] * f[3])[:4]
        cx, cy = x + w / 2.0, y + h / 2.0
        side = max(w, h) * margin
        x0, y0 = int(cx - side / 2), int(cy - side / 2)
        box = (x0, y0, int(side))
        _FACE_BOX = box
    x0, y0, side = box
    H, W = img.shape[:2]
    x0 = max(0, min(x0, W - 8))
    y0 = max(0, min(y0, H - 8))
    x1, y1 = min(W, x0 + side), min(H, y0 + side)
    patch = img[y0:y1, x0:x1]
    if patch.size == 0:
        return img
    return cv2.resize(patch, (out_size, out_size), interpolation=cv2.INTER_CUBIC)


def find_hwnd(title: str) -> int | None:
    from tools.probe_windows import enum_windows

    cands = [w for w in enum_windows() if title.lower() in (w.title or "").lower()]
    if not cands:
        return None
    cands.sort(key=lambda w: (w.rect[2] - w.rect[0]) * (w.rect[3] - w.rect[1]), reverse=True)
    return cands[0].hwnd


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:10090")
    ap.add_argument("--key", default=os.environ.get("SHENYING_LIVENESS_KEY", ""),
                    help="X-API-Key；默认读环境变量 SHENYING_LIVENESS_KEY")
    ap.add_argument("--title", default="SY-FACE")
    ap.add_argument("--hwnd", type=int, default=0)
    ap.add_argument("--frames", type=int, default=20)
    args = ap.parse_args()

    hwnd = args.hwnd or find_hwnd(args.title)
    if not hwnd:
        print(f"[FAIL] 找不到窗口：{args.title}")
        return 2
    print(f"目标窗口 hwnd={hwnd}（画面里是一张照片，不可能眨眼/张嘴/转头）\n")

    fails: list[str] = []

    r = post(f"{args.url}/api/liveness/challenge", args.key, {"ttl": 120})
    if r.get("code") != 0:
        print(f"[FAIL] 拿挑战失败：{r.get('msg')}")
        return 2
    d = r["data"]
    cid = d["challenge_id"]
    actions = d["actions"]
    print(f"挑战：{cid[:8]}… 动作序列 {actions} 闪光序列 {d.get('flash_pattern')}")

    print(f"\n{'段':>3s} {'动作':8s} {'结果':10s} {'服务端说':40s}")
    for i, act in enumerate(actions):
        frames = capture_frames(hwnd, args.frames)
        if len(frames) < 8:
            print(f"{i:>3d} {act:8s} {'采集失败':10s} 只抓到 {len(frames)} 帧")
            fails.append(f"段{i} 采集不足")
            continue
        rr = post(f"{args.url}/api/liveness/segment", args.key,
                  {"challenge_id": cid, "index": i, "action": act, "frames": frames})
        data = rr.get("data") or {}
        ok = bool(data.get("ok"))
        verdict = "通过（不该！）" if ok else "拒绝（正确）"
        print(f"{i:>3d} {act:8s} {verdict:10s} {str(rr.get('msg'))[:40]}")
        if ok:
            fails.append(f"段{i}({act}) 照片竟然通过了活体")

    # 2d 单帧模式：字段是 image（不是 frames），弱防护，只判"纹理清晰度"
    single = capture_frames(hwnd, 1)
    if single:
        r2 = post(f"{args.url}/api/liveness", args.key,
                  {"mode": "2d", "image": single[0]})
        d2 = r2.get("data") or {}
        detail = d2.get("detail") or {}
        print(f"\n2d 单帧模式：code={r2.get('code')} passed={d2.get('liveness_passed')} "
              f"result={d2.get('liveness_result')} score={d2.get('liveness_score')} "
              f"reason={detail.get('reason')} laplacian={detail.get('laplacian_var')}")

    print()
    if fails:
        print(f"== {len(fails)} 项异常 ==")
        for f in fails:
            print("  - " + f)
        return 1
    print("== 照片回放被正确拒绝 ==")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
