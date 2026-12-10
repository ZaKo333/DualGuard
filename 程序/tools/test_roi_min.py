"""ROI 最小尺寸 / 窗口缩放跟随 的离线回归（不起 WGC、不碰网络）。

跑：python tools\\test_roi_min.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from client.capture import VideoSource  # noqa: E402

fails: list[str] = []
checks = 0


def check(ok: bool, name: str, detail: str = "") -> None:
    global checks
    checks += 1
    print(f"[{'PASS' if ok else 'FAIL'}] {name}{(' — ' + detail) if detail else ''}")
    if not ok:
        fails.append(name)


def main() -> int:
    vs = VideoSource(min_roi_px=160)

    # 1) 太小的框按中心补到最小边长
    x, y, w, h = vs._fit_roi((100, 100, 40, 50), 1000, 700)
    check(w >= 160 and h >= 160, "小框被补到最小尺寸", f"{w}x{h}")
    check(abs((x + w / 2) - (100 + 20)) <= 1 and abs((y + h / 2) - (100 + 25)) <= 1,
          "补尺寸时保持框中心不动", f"cx≈{x + w / 2:.0f} cy≈{y + h / 2:.0f}")

    # 2) 靠边的框不能被推出画面
    x, y, w, h = vs._fit_roi((-30, -20, 40, 40), 1000, 700)
    check(x >= 0 and y >= 0, "负坐标被夹回画面内", f"{x},{y}")
    check(x + w <= 1000 and y + h <= 700, "框不越界", f"{x + w},{y + h}")

    # 3) 大框原样保留（不缩放正常的人工框选）
    box = (200, 150, 300, 420)
    check(vs._fit_roi(box, 1000, 700) == box, "够大的框原样通过", str(box))

    # 4) 窗口放大一倍，ROI 跟着放大一倍
    vs2 = VideoSource(min_roi_px=160)
    vs2.roi = (100, 100, 200, 300)
    vs2._rescale_roi(1000, 700)
    check(vs2.roi == (100, 100, 200, 300), "首帧只记尺寸，不改 ROI", str(vs2.roi))
    vs2._rescale_roi(2000, 1400)
    check(vs2.roi == (200, 200, 400, 600), "窗口放大后 ROI 等比放大", str(vs2.roi))
    vs2._rescale_roi(1000, 700)
    check(vs2.roi == (100, 100, 200, 300), "窗口缩回后 ROI 也缩回", str(vs2.roi))

    # 5) 窗口变窄时 ROI 不能被拉成负宽高
    vs3 = VideoSource(min_roi_px=160)
    vs3.roi = (900, 600, 400, 400)
    vs3._rescale_roi(1000, 700)
    vs3._rescale_roi(320, 240)
    x, y, w, h = vs3._fit_roi(vs3.roi, 320, 240)
    check(w > 0 and h > 0, "缩到很小时 ROI 仍是正的", f"{w}x{h}")
    check(x + w <= 320 and y + h <= 240, "缩到很小时 ROI 不越界", f"{x + w},{y + h}")

    # 6) 人脸像素尺寸要一路传出来（ROI 够大 ≠ 脸够大）
    import numpy as np

    from client.roi import MeetingRoiFinder

    f = MeetingRoiFinder()
    ratio, n, px = f._faces_in((0, 0, 200, 200), [(50, 50, 80, 90)])
    check(n == 1 and px == 80, "人脸短边按 min(w,h) 计算", f"n={n} px={px}")
    zero = f._faces_in((0, 0, 200, 200), [(900, 900, 80, 80)])
    check(zero == (0.0, 0, 0), "框外的人脸不算进来", str(zero))

    frame = np.zeros((480, 640, 3), dtype=np.uint8)
    rect, score, faces, face_px = f._pick([(0, 0, 200, 200)], frame, faces=[(50, 50, 30, 34)])
    check(faces == 1 and face_px == 30, "_pick 透出人脸短边", f"faces={faces} px={face_px}")
    rect2, _s2, _f2, px2 = f._pick([(0, 0, 200, 200)], frame, faces=[])
    check(px2 == 0, "没有脸时 face_px 为 0（而不是 0 尺寸的幻觉）", f"px={px2}")

    # 6) 只拉宽/只拉高（画面比例变了）：等比缩放 + 居中留边，不能横向拉歪
    #    用户把窗口拉宽时，会议软件不会把画面拉伸，而是补黑边；宽高各按比例
    #    缩换算出来的框会横向过宽，越拉越歪。
    vs4 = VideoSource(min_roi_px=160)
    vs4.roi = (400, 225, 400, 225)      # 1600x900 里居中的正方形
    vs4._rescale_roi(1600, 900)
    vs4._rescale_roi(1600, 450)          # 只压高度：s=0.5，横向留边
    x, y, w, h = vs4.roi
    # 原框 (400,225,400,225) 中心在 (600,337.5)。只压高度时 s=0.5、画面横向居中留边
    # ox=(1600-800)/2=400 → 新中心 x=400+600*0.5=700，y=337.5*0.5≈169。
    # 高度 112 会被 min_roi_px=160 撑大（"最小尺寸保证"，中心不动），所以只查宽度与中心。
    check(w == 200, "只压高度时按等比缩放（宽度减半）", f"{w}x{h}")
    check(abs((x + w / 2) - 700) <= 2 and abs((y + h / 2) - 169) <= 2,
          "只压高度后中心跟着画面走", f"c=({x + w / 2:.0f},{y + h / 2:.0f})")

    vs5 = VideoSource(min_roi_px=160)
    vs5.roi = (400, 225, 400, 225)
    vs5._rescale_roi(1600, 900)
    vs5._rescale_roi(3200, 900)          # 只拉宽：s=1.0，画面两侧补黑边
    x, y, w, h = vs5.roi
    check((w, h) == (400, 225), "只拉宽时尺寸不变（画面没放大）", f"{w}x{h}")
    check(abs((y + h / 2) - 337) <= 2, "只拉宽后仍纵向居中", f"cy={y + h / 2:.0f}")

    # 7) 多次连续 resize 不能累积漂移（用户会一直拉着窗口边缘试）
    vs6 = VideoSource(min_roi_px=160)
    vs6.roi = (400, 225, 400, 225)
    vs6._rescale_roi(1600, 900)
    for _ in range(6):
        vs6._rescale_roi(1760, 990)
        vs6._rescale_roi(1600, 900)
    check(vs6.roi == (400, 225, 400, 225) or abs(vs6.roi[2] - 400) <= 8,
          "来回 resize 不漂移（像素换算）", str(vs6.roi))

    # 8) 人工框选用归一化坐标：来回拉伸 20 次后应当一像素不差
    vs7 = VideoSource(min_roi_px=160)
    vs7._rescale_roi(1600, 900)              # 先让视频源知道当前尺寸
    vs7.set_roi((400, 225, 400, 225), "手动框选")
    check(vs7._roi_norm is not None, "人工框选会记下归一化坐标", str(vs7._roi_norm))
    for _ in range(20):
        vs7._rescale_roi(1760, 990)
        vs7._rescale_roi(1600, 900)
    check(vs7.roi == (400, 225, 400, 225), "人工框选来回拉伸 20 次零漂移", str(vs7.roi))
    vs7.set_roi(None)
    check(vs7._roi_norm is None and vs7.auto_roi, "解除框选后归一化坐标一并清掉")

    print()
    if fails:
        print(f"{len(fails)} 项失败：" + "；".join(fails))
        return 1
    print(f"全部 {checks} 项通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
