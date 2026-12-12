"""会议窗口里的人像区自动定位。

为什么必须做这件事：
    腾讯会议 1:1 宫格里，参会者视频只占整窗的一小块。实测 1022x676 的窗口里，
    人像格只有约 160x240（占画面 5%）。整窗直接送人脸检测器，检测器多半返回
    "没有脸"，于是每一帧都白传——带宽花了，结论什么都没有。

怎么找（单帧 2~8ms）：
    1. 先出候选：对连续帧做 |diff| 并做衰减累积，取所有"够大、够方"的矩形作为
       候选（宫格里每个视频格都是一个候选）。画面长时间不动时退化成"颜色与背景
       不同的矩形"。
    2. 再给候选打分：`0.5 × 运动能量 + 1.0 × 人脸占比 + 0.5 × 人脸宽度占比`。
       只取"最大运动块"在多人会议里会框错人——举手、翻页、字幕滚动都可能比说话
       的人动得厉害。而我们要检测的是**有脸的那一块**，所以人脸存在性是主项，
       运动能量只是辅助（区分同一格里是真人还是静态头像）。
    3. 人脸用 opencv 自带的 Haar 级联（~900KB，随 opencv-python 一起装好），
       不引入任何深度学习框架——客户端必须保持轻量。它只用来"挑格子"，不参与
       真伪判定，所以级联器的精度足够。
    4. 选中后按 EMA 平滑，并要求"连续命中同一块"才回报，避免闪烁的动画把 ROI 带偏。

坐标系约定：返回的是**原始帧**坐标，内部按 work_width 缩小后再放大回去。
"""

from __future__ import annotations

import time
from dataclasses import dataclass

import numpy as np


@dataclass
class RoiBox:
    x: int
    y: int
    w: int
    h: int
    conf: float = 0.0
    source: str = ""      # "motion" | "static" | "manual"
    stable: int = 0
    score: float = 0.0
    faces: int = 0
    # 最大人脸的短边像素（原图坐标）。ROI 够大不代表脸够大：宫格里格子 200px、
    # 人站得远时脸只有 40px，模型拿到这种尺寸只会给"看不清"，必须上报这个数。
    face_px: int = 0
    # 最大人脸在原图里的矩形。退化估计必须在脸上算：ROI 里还带着肩膀和背景，
    # 背景的硬边缘会把 edge_density 抬回去，磨皮就被量成"轻微平滑"了。
    face_box: tuple[int, int, int, int] | None = None

    def as_tuple(self) -> tuple[int, int, int, int]:
        return (self.x, self.y, self.w, self.h)

    def __str__(self) -> str:
        return f"{self.x},{self.y},{self.w}x{self.h} ({self.source}, conf={self.conf:.2f})"


class MeetingRoiFinder:
    """在会议窗口的画面里找视频格。

    用法：
        finder = MeetingRoiFinder()
        box = finder.update(frame_bgr)   # 每帧调一次，回来 None 表示还没找准
    """

    def __init__(
        self,
        work_width: int = 480,
        min_area_ratio: float = 0.015,
        max_area_ratio: float = 0.85,
        motion_thresh: int = 6,
        decay: float = 0.88,
        need_stable: int = 3,
        smooth: float = 0.4,
        max_candidates: int = 6,
    ) -> None:
        self.work_width = work_width
        self.min_area_ratio = min_area_ratio
        self.max_area_ratio = max_area_ratio
        self.motion_thresh = motion_thresh
        self.decay = decay
        self.need_stable = need_stable
        self.smooth = smooth
        self.max_candidates = max_candidates

        self._prev_gray: np.ndarray | None = None
        self._motion: np.ndarray | None = None
        self._frames = 0
        self._cand: tuple[int, int, int, int] | None = None   # work 坐标
        self._hits = 0
        self._box: RoiBox | None = None
        self._smoothed: tuple[int, int, int, int] | None = None  # work 坐标
        self._scale = 1.0
        self._shape: tuple[int, int] | None = None
        self._det = None              # 延迟加载：没人脸检测器也要能 import 本模块
        self._det_failed = False
        self._last_scores: list[tuple[float, tuple[int, int, int, int]]] = []
        # 选中候选里那张最大的人脸（工作坐标），跟着 RoiBox.face_box 回原图
        self._last_face_rect: tuple[int, int, int, int] | None = None

    # ------------------------------------------------------------------ 公共

    @property
    def box(self) -> RoiBox | None:
        return self._box

    def reset(self) -> None:
        self._prev_gray = None
        self._motion = None
        self._frames = 0
        self._cand = None
        self._hits = 0
        self._box = None
        self._smoothed = None

    def update(self, frame_bgr: np.ndarray) -> RoiBox | None:
        """喂一帧 BGRA/BGR 画面，返回当前认定的 ROI（还没找准则返回 None）。"""
        import cv2

        if frame_bgr is None or frame_bgr.size == 0:
            return self._box
        h, w = frame_bgr.shape[:2]
        if self._shape != (h, w):          # 窗口尺寸变了就重来
            self.reset()
            self._shape = (h, w)

        scale = min(1.0, self.work_width / float(w))
        self._scale = scale
        small = frame_bgr if scale >= 0.999 else cv2.resize(
            frame_bgr, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA
        )
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY) if small.shape[2] == 3 else small[:, :, 0]
        self._frames += 1

        cands_motion = self._update_motion(gray)
        # 静态候选必须**每帧都算并与运动候选合并**，不能只在"没运动"时兜底：
        # 有人开着摄像头但几乎不动（静坐看书、光线好噪声低）时，那一格在运动掩膜里
        # 是空的，只靠运动候选就永远选不到有脸的那格。第一次实测就是这么翻车的。
        cands_static: list[tuple[int, int, int, int]] = []
        if self._frames >= 2:
            cands_static = self._detect_static(small)

        cands = _merge_rects(cands_motion, cands_static)
        src = "motion" if cands_motion else "static"
        # 有候选、或还没锁定 ROI 时才跑人脸检测；已经锁定时不必每帧都跑
        det_faces = self._detect_faces(small) if (cands or self._box is None) else []
        cand: tuple[int, int, int, int] | None = None
        score = 0.0
        faces = 0
        face_px = 0
        if cands:
            # 整帧只检测一次人脸：逐候选检测会因尺寸变化反复重建 DNN 图，慢一个数量级
            cand, score, faces, face_px = self._pick(
                cands, small, det_faces, prev=self._cand
            )
        if cand is None and det_faces:
            # 兜底：整窗一片前景（黑边+人像占满，没有"像视频格"的矩形）或画面完全静止时，
            # 用最大人脸反推 ROI。12-12 实测：812x1247 的会议窗口里人脸 105x139，
            # 静态候选为空 → ROI 永远 None，客户端一路「未找到人像，已降帧」，
            # 画面里明明一张大脸却始终没有结论。
            fr = max(det_faces, key=lambda r: r[2] * r[3])
            pad = int(max(fr[2], fr[3]) * 0.8)
            x0 = max(0, fr[0] - pad)
            y0 = max(0, fr[1] - pad)
            x1 = min(int(small.shape[1]), fr[0] + fr[2] + pad)
            y1 = min(int(small.shape[0]), fr[1] + fr[3] + pad)
            cand = (x0, y0, x1 - x0, y1 - y0)
            self._last_face_rect = fr
            src, score, faces, face_px = "face", 0.0, len(det_faces), int(min(fr[2], fr[3]))
        if cand is not None and self._last_face_rect is not None:
            # 找到脸就把框收紧到脸周围：会议窗口里大面积是黑边/背景，按整格送出去
            # 会让编码后的脸只剩几十像素（实测 79px），退化档位判不出、复核器也裁不准。
            cand = _tighten_to_face(cand, self._last_face_rect, small.shape[1], small.shape[0])
        if cand is not None:
            if self._cand is not None and _iou(self._cand, cand) > 0.5:
                self._hits += 1
            else:
                self._cand = cand
                self._hits = 1
            if self._hits >= self.need_stable:
                self._box = self._smooth(cand, src, score=score, faces=faces,
                                         face_px=face_px, face_rect=self._last_face_rect)
        return self._box

    # ------------------------------------------------------------------ 内部

    def _update_motion(self, gray: np.ndarray) -> list[tuple[int, int, int, int]]:
        import cv2

        if self._prev_gray is None or self._prev_gray.shape != gray.shape:
            self._prev_gray = gray
            self._motion = np.zeros_like(gray)
            return []

        diff = cv2.absdiff(gray, self._prev_gray)
        self._prev_gray = gray
        # 衰减累积：偶尔动一下的像素会被抹掉，持续动的（视频格）会留下来
        self._motion = np.maximum(self._motion.astype(np.float32) * self.decay, diff.astype(np.float32))

        mask = (self._motion > self.motion_thresh).astype(np.uint8) * 255
        if cv2.countNonZero(mask) == 0:
            return []
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8), iterations=2)
        mask = cv2.dilate(mask, np.ones((5, 5), np.uint8), iterations=1)
        return self._candidate_rects(mask)

    def _detect_static(self, small: np.ndarray) -> list[tuple[int, int, int, int]]:
        """找"与背景纯色不同的矩形"。用于画面暂时不动的情况。

        背景色取**全图出现最多的颜色**，不是边缘中位色：会议窗口顶部有工具栏
        （深灰但比背景亮），用四条边的中位色当背景，实测会被工具栏带偏，导致整个
        背景都被判成前景、所有格子糊成一坨。
        """
        import cv2

        # 背景色取全图出现最多的颜色。**不要用 np.unique(axis=0) 求众数**：
        # 48 万像素的三元组排序实测要 163ms，整个定位管线就是被这一句拖垮的。
        # 打包成 15 位键再 bincount，同样的答案 1~2ms 就出来了。
        q = small.astype(np.uint16) >> 3
        key = ((q[:, :, 2] << 10) | (q[:, :, 1] << 5) | q[:, :, 0]).ravel()
        hist = np.bincount(key, minlength=1 << 15)
        k = int(hist.argmax())
        bg = np.array([(k & 0x1F) << 3, ((k >> 5) & 0x1F) << 3, ((k >> 10) & 0x1F) << 3],
                      dtype=np.int16)
        dist = np.abs(small.astype(np.int16) - bg).max(axis=2)
        mask = (dist > 18).astype(np.uint8) * 255
        if cv2.countNonZero(mask) == 0:
            return []
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8), iterations=2)
        return self._candidate_rects(mask)

    def _candidate_rects(self, mask: np.ndarray) -> list[tuple[int, int, int, int]]:
        """从掩膜里取出所有"像视频格"的矩形，按面积从大到小返回。"""
        import cv2

        cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        H, W = mask.shape[:2]
        total = float(H * W)
        out: list[tuple[int, int, int, int]] = []
        for c in cnts:
            x, y, w, h = cv2.boundingRect(c)
            area = (w * h) / total
            if area < self.min_area_ratio or area > self.max_area_ratio:
                continue
            # 太扁/太长的不是视频格（多半是工具栏、分割线）
            ar = w / max(h, 1)
            if ar < 0.25 or ar > 4.0:
                continue
            out.append((x, y, w, h))
        out.sort(key=lambda r: r[2] * r[3], reverse=True)
        return out[: self.max_candidates]

    # ------------------------------------------------------------- 候选打分

    def _load_cascade(self):
        """延迟加载人脸检测器（YuNet）。老版本这里用 Haar，OpenCV 5.x 已移除。"""
        if self._det is not None or self._det_failed:
            return self._det
        try:
            from client.facedet import FaceDet

            det = FaceDet()
            if not det.available:
                raise RuntimeError(det.reason or "人脸检测器不可用")
            self._det = det
        except Exception:  # noqa: BLE001
            # 没检测器也要能工作：退化成纯运动打分，只是挑格子会笨一点
            self._det_failed = True
            self._det = None
        return self._det

    def _face_stats(self, crop_bgr: np.ndarray) -> tuple[float, int]:
        """返回 (最大人脸面积占裁剪面积的比例, 人脸数)。没人脸返回 (0, 0)。

        注意：**逐候选调用**时每换一个尺寸都要重建 DNN 图，实测 6 个候选把单帧拖到
        154ms（正常只要十几毫秒）。所以正常路径走 `_detect_faces` 一次性检测整帧，
        这个函数只留给单独调试用。
        """
        det = self._load_cascade()
        if det is None or crop_bgr is None or crop_bgr.size == 0:
            return 0.0, 0
        return det.biggest_ratio(crop_bgr)

    def _detect_faces(self, img: np.ndarray) -> list[tuple[int, int, int, int]]:
        """整帧检测一次人脸，返回 [(x, y, w, h), ...]（工作坐标）。"""
        det = self._load_cascade()
        if det is None or img is None or img.size == 0:
            return []
        return [(d[0], d[1], d[2], d[3]) for d in det.detect(img)]

    @staticmethod
    def _faces_in(
        cand: tuple[int, int, int, int], faces: list[tuple[int, int, int, int]]
    ) -> tuple[float, int, int]:
        """候选框内的人脸：返回 (最大人脸占候选面积比例, 人脸数, 最大人脸短边)。

        按"人脸中心是否落在候选框里"归属，而不是按交并比：格子边框常常切掉半张脸，
        用 IoU 会把它们判成两张不相干的东西。
        """
        x, y, w, h = cand
        if w <= 0 or h <= 0:
            return 0.0, 0, 0
        best = 0
        best_px = 0
        n = 0
        for (fx, fy, fw, fh) in faces:
            cx, cy = fx + fw / 2, fy + fh / 2
            if x <= cx <= x + w and y <= cy <= y + h:
                n += 1
                if fw * fh > best:
                    best = fw * fh
                    best_px = min(fw, fh)
        return (best / float(w * h), n, best_px) if n else (0.0, 0, 0)

    def _pick(
        self,
        cands: list[tuple[int, int, int, int]],
        img: np.ndarray,
        faces: list[tuple[int, int, int, int]] | None = None,
        prev: tuple[int, int, int, int] | None = None,
    ) -> tuple[tuple[int, int, int, int] | None, float, int, int]:
        """按"有脸优先，再比脸大、再比动得多"给候选打分，挑最高的一个。

        权重：`2.0×有脸 + 2.5×人脸绝对尺寸 + 0.6×人脸面积占比 + 0.5×人脸宽度占比 + 0.3×运动能量`。

        「有脸」必须是硬门槛而不是加权项：实测运动项单独就能顶到 0.5，光靠比例
        去和脸竞争时，一条滚动的字幕条（146x68，score 0.500）会赢过真人格子
        （83x140，score 0.410）。加 2.0 的存在性奖励之后，无脸格的天花板是 0.3，
        有脸格的下限是 2.0，两者不再同一量级。运动项保留，是为了在宫格里有多张脸
        时偏向正在说话的那个人。

        **绝对尺寸项压过面积占比（2026-11-29 真机翻车后加的）**：腾讯会议演讲者
        布局下，中间大画面人脸约 300px、右侧参会人缩略图人脸约 90px。可"人脸面积
        占比"是相对候选框算的——缩略图紧贴着脸，占比 0.9；大画面里脸只占三分之一，
        占比 0.35。结果小缩略图以 3.37 压过大画面的 3.06，ROI 锁到了旁边听会的人，
        检测的是"谁的格子贴得紧"而不是"谁的脸在画面里最大"。绝对尺寸项以 120px
        （工作坐标，约等于原图 256px）为满分线，大脸直接吃满 2.5 分。
        """
        if faces is None:
            faces = self._detect_faces(img)
        best: tuple[int, int, int, int] | None = None
        best_score = -1.0
        best_faces = 0
        best_px = 0
        scored: list[tuple[float, tuple[int, int, int, int]]] = []

        for (x, y, w, h) in cands:
            if w < 24 or h < 24:
                continue
            if self._motion is not None and self._motion.shape[:2] == img.shape[:2]:
                # 运动能量归一化到 0~1：×4 后多数视频格都能进到有效区间
                m = min(1.0, float(np.mean(self._motion[y:y + h, x:x + w])) / 255.0 * 4.0)
            else:
                m = 0.0
            face_ratio, n_faces, face_px = self._faces_in((x, y, w, h), faces)
            face_w = min(1.0, face_ratio ** 0.5) if n_faces else 0.0
            # 人脸绝对尺寸（短边，工作坐标）；120px 封顶，避免超大脸把其它项全压掉
            face_size = min(1.0, face_px / 120.0) if n_faces else 0.0
            score = (
                (2.0 if n_faces else 0.0)
                + 2.5 * face_size
                + 0.6 * face_ratio
                + 0.5 * face_w
                + 0.3 * m
            )
            # 惯性：和当前框重叠就加分。会议里大画面那张脸是歪的、会间歇性检不到，
            # 一旦漏检就会跳到旁边"贴得紧"的参会人缩略图上，两边来回横跳。
            # 有了惯性，只要上一帧的位置仍然是个合理候选，就优先守住它。
            if prev is not None and _iou(prev, (x, y, w, h)) > 0.3:
                score += 0.8
            scored.append((score, (x, y, w, h)))
            if score > best_score:
                best, best_score, best_faces, best_px = (x, y, w, h), score, n_faces, face_px
                self._last_face_rect = self._biggest_face_in((x, y, w, h), faces)

        # 谁都没脸时人脸项全为 0，等于纯运动打分——这正是"对面还没开摄像头"的期望行为
        scored.sort(key=lambda t: t[0], reverse=True)
        self._last_scores = scored
        return best, best_score, best_faces, best_px

    @staticmethod
    def _biggest_face_in(
        cand: tuple[int, int, int, int], faces: list[tuple[int, int, int, int]]
    ) -> tuple[int, int, int, int] | None:
        """候选框里最大的那张脸（工作坐标）。退化估计要在**脸**上算，不是整块 ROIn——
        ROIn 含肩膀和背景，背景的边缘会把 edge_density 抬回去，磨皮就白量了。"""
        x, y, w, h = cand
        best = None
        best_area = 0
        for (fx, fy, fw, fh) in faces:
            cx, cy = fx + fw / 2, fy + fh / 2
            if x <= cx <= x + w and y <= cy <= y + h and fw * fh > best_area:
                best, best_area = (fx, fy, fw, fh), fw * fh
        return best

    def _smooth(self, cand: tuple[int, int, int, int], src: str,
                score: float = 0.0, faces: int = 0, face_px: int = 0,
                face_rect: tuple[int, int, int, int] | None = None) -> RoiBox:
        # 平滑必须在**工作坐标**里做：cand 是缩小后的坐标，而 self._box 已经换算
        # 回原图。两者混着插值会得到负数宽高（实测 -6388x-1523），所以单独存一份。
        if self._smoothed is None:
            self._smoothed = cand
        else:
            a = self.smooth
            px, py, pw, ph = self._smoothed
            self._smoothed = (
                int(px + a * (cand[0] - px)),
                int(py + a * (cand[1] - py)),
                int(pw + a * (cand[2] - pw)),
                int(ph + a * (cand[3] - ph)),
            )
        x, y, w, h = self._smoothed
        # 回原图坐标，并稍微外扩：视频格边缘常被圆角/边框吃掉几个像素
        s = self._scale or 1.0
        X, Y = int(x / s), int(y / s)
        W2, H2 = int(w / s), int(h / s)
        pad_x, pad_y = int(W2 * 0.06), int(H2 * 0.06)
        if self._shape:
            Hfull, Wfull = self._shape
            X = max(0, X - pad_x)
            Y = max(0, Y - pad_y)
            W2 = min(Wfull - X, W2 + 2 * pad_x)
            H2 = min(Hfull - Y, H2 + 2 * pad_y)
        fb = None
        if face_rect is not None:
            fx, fy, fw, fh = face_rect
            fb = (int(fx / s), int(fy / s), max(1, int(fw / s)), max(1, int(fh / s)))
        return RoiBox(X, Y, W2, H2, conf=float(self._hits), source=src,
                      stable=self._hits, score=float(score), faces=int(faces),
                      face_px=int(round(face_px / s)) if face_px else 0, face_box=fb)


def _merge_rects(
    a: list[tuple[int, int, int, int]], b: list[tuple[int, int, int, int]]
) -> list[tuple[int, int, int, int]]:
    """合并两组候选，重叠的只留大的那个。

    运动框和静态框经常是同一格的两个近似版本（一个贴紧人脸运动区，一个框住整格），
    不合并就会让同一格在打分里出现两次，选中结果随之抖动。
    """
    out: list[tuple[int, int, int, int]] = list(a)
    for r in b:
        if any(_iou(r, o) > 0.6 for o in out):
            continue
        out.append(r)
    return out


def _tighten_to_face(cand: tuple[int, int, int, int], face: tuple[int, int, int, int],
                     W: int, H: int, pad: float = 1.35, min_side: int = 72) -> tuple[int, int, int, int]:
    """把候选格收紧成"人脸 + 边距"的方形框（坐标系与 cand/face 相同）。"""
    x, y, w, h = face
    if w <= 0 or h <= 0:
        return cand
    cx, cy = x + w / 2.0, y + h / 2.0
    side = max(w, h) * pad
    nw = int(min(max(side, min_side), W))
    nh = int(min(max(side, min_side), H))
    nx = int(max(0, min(round(cx - nw / 2.0), W - nw)))
    ny = int(max(0, min(round(cy - nh / 2.0), H - nh)))
    # 收紧后比原候选还大就没意义（比如脸在角落把框撑到整屏），保持原样
    if nw * nh >= cand[2] * cand[3]:
        return cand
    return (nx, ny, nw, nh)


def _iou(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    ix = max(0, min(ax + aw, bx + bw) - max(ax, bx))
    iy = max(0, min(ay + ah, by + bh) - max(ay, by))
    inter = ix * iy
    union = aw * ah + bw * bh - inter
    return inter / union if union > 0 else 0.0


class RoiCache:
    """给采集线程用的薄封装：限频跑检测、记录最后一次结果与耗时。"""

    def __init__(self, every: int = 2) -> None:
        self.finder = MeetingRoiFinder()
        self.every = max(1, every)
        self._n = 0
        self.last_ms = 0.0
        self.updates = 0

    def feed(self, frame_bgr: np.ndarray) -> RoiBox | None:
        self._n += 1
        if self._n % self.every:
            return self.finder.box
        t0 = time.perf_counter()
        box = self.finder.update(frame_bgr)
        self.last_ms = (time.perf_counter() - t0) * 1000.0
        self.updates += 1
        return box
