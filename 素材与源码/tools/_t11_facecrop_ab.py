"""T11 直接验证：facecrop 兜底到底救回多少帧（不需要上游服务）。

做法：从会议窗口抓一段帧 → 每帧跑 FaceDet 拿人脸框 → 用两种口径裁脸：
  A 旧行为：只在框内找脸（`FaceCropper._detect_once(img, box)`），检不出返回 None
            → 服务端就是这条路上游回 `code=2102 未检测到人脸`
  B 新行为：框内检不出就全图再检一次（`FaceCropper.detect(img, box)`）

用法：python tools/_t11_facecrop_ab.py --hwnd 5248272 --seconds 20 --fps 4
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402
from windows_capture import WindowsCapture  # noqa: E402

from client.facedet import FaceDet  # noqa: E402
from server.core.facecrop import FaceCropper  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hwnd", type=int, required=True)
    ap.add_argument("--seconds", type=float, default=20.0)
    ap.add_argument("--fps", type=float, default=4.0)
    ap.add_argument("--save-dir", default="")
    a = ap.parse_args()

    frames: list[np.ndarray] = []
    cap = WindowsCapture(cursor_capture=False, draw_border=False, window_name=None)
    cap.window_hwnd = a.hwnd

    @cap.event
    def on_frame_arrived(frame, _ctl):  # noqa: ANN001
        if len(frames) < int(a.seconds * a.fps):
            frames.append(frame.frame_buffer.copy())

    @cap.event
    def on_closed():
        pass

    import threading

    threading.Thread(target=cap.start, daemon=True).start()
    t0 = time.time()
    while len(frames) < int(a.seconds * a.fps) and time.time() - t0 < a.seconds + 10:
        time.sleep(0.2)
    try:
        cap.stop()
    except Exception:  # noqa: BLE001
        pass
    print(f"[grab] 收到 {len(frames)} 帧")

    det = FaceDet(score_thr=0.6)
    cropper = FaceCropper()
    save_dir = Path(a.save_dir) if a.save_dir else None
    if save_dir:
        save_dir.mkdir(parents=True, exist_ok=True)

    n = 0
    no_face = 0
    box_ok = 0
    box_fail_old = 0        # 旧行为失败（上游会回 2102）
    rescued = 0             # 兜底救回来
    both_fail = 0
    for i, bgr in enumerate(frames):
        if bgr.ndim == 4:
            bgr = bgr[0]
        if bgr.shape[2] == 4:
            bgr = bgr[:, :, :3]
        dets = det.detect(bgr)
        box = max(dets, key=lambda t: t[2] * t[3]) if dets else None
        if not box:
            no_face += 1
            continue
        n += 1
        x, y, w, h = box[0], box[1], box[2], box[3]
        # 新行为：框内检不出就整图再检（facecrop.detect 内部带兜底与四朝向）
        rect_new = cropper.detect(bgr, (x, y, w, h))
        # 旧行为：只在框内、只试正立（`_detect_once` 收的是 ROI 图像，不是 (img, box)）
        roi = bgr[max(0, y):max(0, y) + h, max(0, x):max(0, x) + w]
        try:
            old_hits = cropper._detect_once(roi)  # noqa: SLF001
        except Exception:  # noqa: BLE001
            old_hits = []
        if rect_new is not None:
            box_ok += 1
        if not old_hits:
            box_fail_old += 1
            if rect_new is not None:
                rescued += 1
            else:
                both_fail += 1
        if save_dir and not old_hits and i % 3 == 0:
            crop = cropper.crop(bgr, (x, y, w, h))
            if crop is not None:
                import cv2

                cv2.imwrite(str(save_dir / f"f{i:03d}_rescued.jpg"), crop)

    print(f"[统计] 有脸帧 {n} / 无脸帧 {no_face} / 总 {len(frames)}")
    if n:
        print(f"[A 旧行为] 框内检不出 {box_fail_old} 帧（{box_fail_old / n * 100:.1f}%）→ 这些帧会变成上游 2102")
        print(f"[B 新行为] 兜底救回 {rescued} 帧（占失败 {rescued / max(1, box_fail_old) * 100:.0f}%），仍失败 {both_fail}")
        print(f"[结论] 修复把无脸帧比例从 {box_fail_old / n * 100:.1f}% 降到 {both_fail / n * 100:.1f}%")
    return 0


if __name__ == "__main__":
    sys.exit(main())
