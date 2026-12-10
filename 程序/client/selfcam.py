"""本机摄像头，只给"活体核验"用。

**为什么不能复用会议窗口的画面**：会议窗口里显示的是对方（远端参会人）的视频，
而活体核验要证明的是"坐在本机镜头前的这个人是不是真人"。拿远端的画面去做
张嘴/转头挑战，对方根本不知道自己在被要求转头的时刻，必然被判失败——
2026-11-29 第一次真机就是这么撞墙的（连续 2103「未检测到向左转头」）。

所以活体统一走本机摄像头：用户在镜头前做动作，服务端判；会议画面那条链路
只管"对方的音视频是不是合成的"。两件事本来就不是同一个被检测对象。
"""

from __future__ import annotations

import threading

import numpy as np


class SelfCam:
    """懒打开的本机摄像头，取帧即编码 JPEG（活体只传图，不传视频流）。"""

    def __init__(self, index: int = 0, width: int = 640, height: int = 480,
                 quality: int = 90) -> None:
        self.index = int(index)
        self.width = int(width)
        self.height = int(height)
        self.quality = int(quality)
        self._cap = None
        self._lock = threading.Lock()
        self._err = ""
        self._rot: int | None = None

    @property
    def available(self) -> bool:
        return self._ensure()

    @property
    def reason(self) -> str:
        return self._err or ("本机摄像头已就绪" if self._cap is not None else "未打开")

    def _ensure(self) -> bool:
        import cv2

        with self._lock:
            if self._cap is not None:
                return True
            try:
                # CAP_DSHOW：Windows 上比默认 MSMF 快得多，也不用等它自己超时
                cap = cv2.VideoCapture(self.index, cv2.CAP_DSHOW)
                if not cap.isOpened():
                    cap.release()
                    self._err = f"打不开本机摄像头（index={self.index}）"
                    return False
                cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
                # 头几帧常常是黑的/没对焦，先丢几次再交出去
                for _ in range(4):
                    cap.read()
                self._cap = cap
                self._err = ""
                return True
            except Exception as exc:  # noqa: BLE001
                self._err = f"摄像头异常：{exc}"
                return False

    def grab_jpeg(self) -> bytes | None:
        import cv2

        if not self._ensure():
            return None
        with self._lock:
            ok, frame = self._cap.read()
        if not ok or frame is None:
            return None
        frame = self._orient(np.ascontiguousarray(frame))
        ok2, buf = cv2.imencode(".jpg", frame,
                                [int(cv2.IMWRITE_JPEG_QUALITY), self.quality])
        return buf.tobytes() if ok2 else None

    def _orient(self, frame: "np.ndarray") -> "np.ndarray":
        """把画面转正。

        本机摄像头常常是侧着装/侧着放的（2026-11-29 实测：画面整个转 90°，
        人躺倒在里面）。活体上游用的是正立人脸检测 + 106 点关键点，歪着头进去
        一律"未检测到人脸/动作"，所以这里先按"哪个朝向能检出最大的脸"定一次，
        之后每帧沿用同一个朝向，避免中途转来转去让上游动作判定错乱。
        """
        import cv2

        if self._rot is None:
            # 注意 cv2 的旋转常量：ROTATE_90_CLOCKWISE 就是 0，所以"不旋转"不能用 0 当哨兵，
            # 用 None 表示原样（第一版就用 0 当"不转"，结果选的正是顺时针 90°，被当成不转）。
            # 捡不到脸时不要退回"不转"——本机摄像头是侧装的，不转等于整段送歪脸，
            # 上游只会一直报"未检测到人脸"。默认顺时针 90°，实测这台机器就是它。
            self._rot = int(cv2.ROTATE_90_CLOCKWISE)
            try:
                from .facedet import FaceDet

                det = FaceDet()
                best = 0.0
                for code in (None,
                             cv2.ROTATE_90_CLOCKWISE,
                             cv2.ROTATE_90_COUNTERCLOCKWISE,
                             cv2.ROTATE_180):
                    img = frame if code is None else cv2.rotate(frame, code)
                    got = det._detect_raw(img) if det.available else []
                    # 用"置信度 × 面积"挑：只看面积会被半个侧脸骗过去
                    score = max((s * w * h for (_, _, w, h, s) in got), default=0.0)
                    if score > best:
                        best = score
                        self._rot = -1 if code is None else int(code)
            except Exception:  # noqa: BLE001
                pass
        if self._rot < 0:
            return frame
        return cv2.rotate(frame, self._rot)

    def close(self) -> None:
        with self._lock:
            if self._cap is not None:
                try:
                    self._cap.release()
                except Exception:  # noqa: BLE001
                    pass
                self._cap = None
