"""造一个"假会议窗口"：左边滚动字幕（没脸、动得凶），右边真实人像（有脸、轻微动）。

用途：验证自动 ROI 的择优逻辑在**真窗口、真 WGC、真打包 exe** 下也成立。
开会时对面常常关摄像头，真会议窗里一个人脸都没有，光靠真会议窗没法验证
"有脸优先"这条规则是否生效。

    python tools/make_face_window.py --seconds 600 --title "SY-FACE 靶子"

人像取自 out/cap_01.png（真实会议抓帧），没有这张图就只画字幕条。
"""

from __future__ import annotations

import argparse
import sys
import time
from _tcl_ascii import ensure_tcl      # 中文路径下 Tcl 找不到 init.tcl（第四轮 P1-4）

ensure_tcl()

import tkinter as tk  # noqa: E402
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

ROOT = Path(__file__).resolve().parent.parent
# 用独立素材，不要用 out/cap_*.png：那是 probe_capture.py 的输出，每跑一次就被覆盖，
# 曾经把这个人像靶子悄悄变成一块黑图，导致"ROI 找不到脸"被当成算法回归查了半天。
FACE_SRC = ROOT / "out" / "face_ref.png"


def load_face(target_h: int = 400, beauty: float = 0.0) -> "tk.PhotoImage | None":
    """把真人半身素材放大到指定高度，存临时 PNG 后交给 Tk 自己读。

    不走 Pillow：shenying 环境里没装 Pillow，而 Tk 8.6 原生支持 PNG。
    返回 None 表示素材缺失——调用方要据此显式报错，不要静默画空。

    `beauty` 是磨皮强度（百分比，磨皮半径 = 脸高 × beauty/100），口径与
    `tools/calibrate_degradation.py` 完全一致：只有同一套退化模拟，才能拿它
    验证"客户端看出来的档位"和"服务端算出来的一致"。
    """
    import tempfile

    import cv2

    from shared.imgio import imread, imwrite

    if not FACE_SRC.exists():
        return None
    img = imread(FACE_SRC)
    if img is None or img.size == 0:
        return None
    scale = target_h / float(img.shape[0])
    crop = cv2.resize(img, (max(1, int(img.shape[1] * scale)), target_h),
                      interpolation=cv2.INTER_LANCZOS4)
    if beauty > 0:
        r = max(1, int(round(target_h * beauty / 100.0)))
        crop = cv2.bilateralFilter(crop, d=2 * r + 1, sigmaColor=40, sigmaSpace=r * 2)
    tmp = Path(tempfile.gettempdir()) / "shenying_face_target.png"
    if not imwrite(tmp, crop):
        return None
    return tk.PhotoImage(file=str(tmp))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=600.0)
    ap.add_argument("--title", default="SY-FACE 靶子")
    ap.add_argument("--width", type=int, default=1022)
    ap.add_argument("--height", type=int, default=719)
    ap.add_argument("--interval", type=int, default=120,
                    help="重绘间隔 ms。120=8.3fps，接近真实会议窗口的更新率；"
                         "测 12fps 上传链路时要调小（比如 60=16fps），否则靶子自己就是瓶颈")
    ap.add_argument("--no-face", action="store_true",
                    help="只画滚动条纹，不放人像——用来验证'找不到人脸时降帧'这条退路")
    ap.add_argument("--beauty", type=float, default=0.0,
                    help="磨皮强度百分比（磨皮半径 = 脸高 × 该值/100），"
                         "用来验证'退化联动'：3~5 就该被判成轻微平滑，>=8 判明显磨皮")
    args = ap.parse_args()

    global ImageTk

    root = tk.Tk()
    root.title(args.title)
    root.geometry(f"{args.width}x{args.height}")
    root.configure(bg="#1c1c1c")

    canvas = tk.Canvas(root, width=args.width, height=args.height,
                       bg="#1c1c1c", highlightthickness=0)
    canvas.pack(fill="both", expand=True)

    face = None if args.no_face else load_face(beauty=args.beauty)
    face_id = None
    if face is not None:
        face_id = canvas.create_image(args.width - 260, 100, image=face, anchor="nw")
    elif not args.no_face:
        # 素材缺失时必须吵：静默画空会让后续"找不到人脸"的结论全部作废。
        print(f"[FAIL] 人像素材缺失或无法读取：{FACE_SRC}", file=sys.stderr)
        print("       请先跑 python tools\\probe_capture.py ... 生成素材，"
              "或用 --no-face 显式创建无脸靶子。", file=sys.stderr)
        return 2

    # 人像位置跟随窗口宽度（按比例靠右）。真实的会议软件也是随窗口重排的：
    # 如果这里用固定像素，窗口一缩小人脸就跑到画外，"缩放后 ROI 还能不能盖住脸"
    # 这个测试就变成了测"人脸在不在窗口里"，结论毫无意义。
    def place_face(win_w: int) -> None:
        if face_id is not None:
            canvas.coords(face_id, max(0, int(win_w * 0.72)), 100)

    def on_configure(event) -> None:  # noqa: ANN001
        place_face(event.width)

    canvas.bind("<Configure>", on_configure)
    place_face(args.width)

    bars = []
    for i in range(8):
        bars.append(canvas.create_rectangle(40, 120 + i * 60, 300, 150 + i * 60,
                                            fill="#3a4a5a", outline=""))

    t0 = time.time()
    tick = {"n": 0}

    def step() -> None:
        tick["n"] += 1
        n = tick["n"]
        # 左边疯狂滚动（模拟共享屏幕/字幕条），右边只有 1~2px 的轻微抖动
        for i, b in enumerate(bars):
            y = 100 + ((i * 60 + n * 23) % 520)
            canvas.coords(b, 40, y, 40 + 260, y + 34)
            canvas.itemconfigure(b, fill=("#556677" if (n + i) % 2 else "#2f3f4f"))
        if face_id is not None:
            dx = 1 if n % 2 else 0
            canvas.move(face_id, 0, 0)
            canvas.coords(face_id, max(0, int(canvas.winfo_width() * 0.72)) + dx, 120)
        if time.time() - t0 > args.seconds:
            root.destroy()
            return
        root.after(max(args.interval, 16), step)

    root.after(max(args.interval, 16), step)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
