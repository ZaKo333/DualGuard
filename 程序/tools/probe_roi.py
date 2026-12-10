"""验证会议人像区自动定位（`client/roi.py`）。

用法：
    python tools/probe_roi.py --title "快速会议" --seconds 6
    python tools/probe_roi.py --hwnd 985636 --save out/roi_crop.png

它会抓几秒真实窗口画面，跑定位算法，打印命中框，并把裁出来的那块存成 PNG——
**必须肉眼看一眼**，因为"框到工具栏"和"框到人脸格"在数字上一样漂亮。

注意：这里和 `probe_capture.py` 一样用阻塞的 `cap.start()`，在回调里 stop。
早前用 `start_free_threaded()` + 外部线程 stop，实测会 0xC0000005 访问冲突。
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from client.roi import MeetingRoiFinder
from shared.imgio import imwrite
from tools.probe_windows import enum_windows

OUT_DIR = Path(__file__).resolve().parent.parent / "out"


def find_hwnd(title: str) -> int | None:
    ws = [w for w in enum_windows() if title.lower() in (w.title or "").lower()]
    if not ws:
        return None
    ws.sort(key=lambda w: (w.rect[2] - w.rect[0]) * (w.rect[3] - w.rect[1]), reverse=True)
    return ws[0].hwnd


class _State:
    def __init__(self) -> None:
        self.frames = 0
        self.first = 0.0
        self.last_frame: np.ndarray | None = None
        self.box = None
        self.ms: list[float] = []
        self.error = ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--title", default="快速会议")
    ap.add_argument("--hwnd", type=int, default=0)
    ap.add_argument("--seconds", type=float, default=6.0)
    ap.add_argument("--fps", type=float, default=4.0)
    ap.add_argument("--save", default="out/roi_crop.png")
    args = ap.parse_args()

    hwnd = args.hwnd or find_hwnd(args.title)
    if not hwnd:
        print(f"[FAIL] 找不到标题含 {args.title!r} 的窗口")
        return 1
    print(f"目标窗口 hwnd={hwnd}，采样 {args.seconds}s @ {args.fps}fps")

    from windows_capture import WindowsCapture

    st = _State()
    finder = MeetingRoiFinder()
    cap = WindowsCapture(
        window_hwnd=int(hwnd),
        cursor_capture=False,
        draw_border=False,
        minimum_update_interval=max(1, int(1000 / max(args.fps, 0.1))),
    )
    t_start = time.perf_counter()

    @cap.event
    def on_frame_arrived(frame, capture_control):  # noqa: ANN001
        t_now = time.perf_counter()
        if st.frames == 0:
            st.first = t_now
        st.frames += 1
        t0 = time.perf_counter()
        buf = frame.frame_buffer
        if buf is None or buf.size == 0:
            return
        bgr = np.ascontiguousarray(buf[:, :, :3])
        st.last_frame = bgr
        box = finder.update(bgr)
        if box is not None:
            st.box = box
        st.ms.append((time.perf_counter() - t0) * 1000)
        if t_now - t_start >= args.seconds:
            capture_control.stop()

    @cap.event
    def on_closed():  # noqa: ANN202
        st.error = st.error or "窗口已关闭"

    try:
        cap.start()  # 阻塞到回调里 stop()
    except Exception as e:  # noqa: BLE001
        st.error = f"{type(e).__name__}: {e}"

    if st.error:
        print(f"[FAIL] 抓取异常：{st.error}")
        return 1
    print(f"收到 {st.frames} 帧，定位耗时中位 {np.median(st.ms):.2f}ms 最大 {max(st.ms):.2f}ms")
    if st.frames == 0 or st.last_frame is None:
        print("[FAIL] 一帧都没抓到；窗口可能最小化，或 WGC 未授予访问")
        return 1
    box = st.box
    if box is None:
        print("[FAIL] 定位未收敛。可能是画面完全静止——让对面动一下再试")
        return 1

    h, w = st.last_frame.shape[:2]
    area = box.w * box.h / float(w * h)
    print(f"定位结果：{box}   面积占比 {area * 100:.1f}%   原图 {w}x{h}")
    print(f"打分：score={box.score:.3f}  人脸数={box.faces}  来源={box.source}")

    # 打印其它候选的分数：只报"选中了哪个"看不出择优是否真的起作用，
    # 把落选的分数一起打出来，才能判断差距是"明显更强"还是"瞎猜中了"
    scored = getattr(finder, "_last_scores", [])
    if len(scored) > 1:
        print(f"候选（共 {len(scored)} 个，按分数降序）：")
        for i, (sc, r) in enumerate(scored[:6]):
            mark = "←选中" if (r[0] == box.x and r[1] == box.y) else ""
            print(f"  {i + 1}. score={sc:.3f}  rect={r[2]}x{r[3]} @ ({r[0]},{r[1]}) {mark}")

    x, y, bw, bh = box.as_tuple()
    crop = st.last_frame[y:y + bh, x:x + bw]
    if crop.size == 0:
        print("[FAIL] 裁出来的区域为空，坐标越界")
        return 1
    out = Path(args.save)
    if not out.is_absolute():
        out = OUT_DIR / out.name
    out.parent.mkdir(parents=True, exist_ok=True)
    if not imwrite(out, crop):
        print(f"[FAIL] 写文件失败：{out}")
        return 1

    import cv2

    marked = st.last_frame.copy()
    cv2.rectangle(marked, (x, y), (x + bw, y + bh), (0, 0, 255), 3)
    marked_path = out.with_name(out.stem + "_marked.png")
    imwrite(marked_path, marked)

    print(f"裁剪图：{out}")
    print(f"标注图：{marked_path}")
    ok = 0.01 <= area <= 0.9 and bw >= 64 and bh >= 64
    print("[PASS] 框大小合理，看标注图确认框住了人像格" if ok else "[WARN] 框大小可疑，肉眼确认")
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
