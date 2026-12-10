"""人脸太小就**根本不判**（2026-12-03 真机事故的回归）。

事故经过：会议里那位真人离镜头远，`自动定位人像区 172x172（人脸仅 86px）`，
服务端照常把 86px 的糊块送模型 → 拿到 0.55 → 3 批 EMA 推到 0.72 → 界面「高危」。
根因是 `_face_region()` 已经判定"脸太小、返回 None"，但 `_on_face()` 仍然调了模型。

修法：`region is None` 时直接返回 `p_fake=None`，不调模型、不污染 EMA，并把
`faces_too_small` 单独计数（和 `faces_no_result` 分开：那是"模型挂了"，这是"没送模型"）。

这个用例锁三件事：
1. 86px 的脸 → 模型**一次都不许调**；
2. 回包 `p_fake is None`、`quality.face_tier == "too_small"`、note 里写着门槛；
3. 200px 的脸 → 正常调模型（别把好脸也一起挡掉）。
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import cv2                                        # noqa: E402
import numpy as np                                # noqa: E402

from shared.protocol import Frame, MsgType        # noqa: E402
from server.core.fusion import FusionConfig        # noqa: E402
from server.core.session import SMALL_FACE_PX, Session  # noqa: E402

REAL = ROOT / "out" / "face_ref.png"


class CountingAnalyzer:
    """假分析器：只数被调了几次，并回一个固定分。"""

    name = "stub"

    def __init__(self, p: float = 0.55) -> None:
        self.p = p
        self.calls = 0

    def analyze(self, img, meta):                  # noqa: ANN001
        self.calls += 1
        return SimpleNamespace(to_dict=lambda: {
            "p_fake": self.p,
            "backend": self.name,
            "note": "stub",
        })


def make_frame(jpeg: bytes, face_px: int) -> Frame:
    return Frame(
        mtype=MsgType.FACE_ROI_JPEG,
        seq=1,
        t_ms=0,
        meta={
            "session_id": "test-small-face",
            "frame_idx": 0,
            "face_px": face_px,
            "face_box": None,
        },
        payload=jpeg,
    )


def crop_face(path: Path) -> bytes:
    """裁"脸+22% 边距"并编码成 JPEG——模拟客户端真正发上来的补丁。

    走 `client.facedet.FaceDet`，别直接用 `cv2.FaceDetectorYN`：
    中文路径下它读模型会报 `Can't read ONNX file`（这个坑 2026-11-29 踩过一次）。
    """
    from client.facedet import FaceDet

    img = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise SystemExit(f"读不到夹具 {path}")
    faces = FaceDet().detect(img)
    if not faces:
        raise SystemExit(f"夹具里没检出人脸 {path}")
    x, y, w, h, _ = max(faces, key=lambda f: f[2] * f[3])
    pad = int(max(w, h) * 0.22)
    x0, y0 = max(0, x - pad), max(0, y - pad)
    x1, y1 = min(img.shape[1], x + w + pad), min(img.shape[0], y + h + pad)
    patch = img[y0:y1, x0:x1]
    if min(patch.shape[:2]) < 160:                 # 上游要求短边≥160，这里放大只为能编码
        s = 160 / min(patch.shape[:2])
        patch = cv2.resize(patch, None, fx=s, fy=s, interpolation=cv2.INTER_LINEAR)
    return cv2.imencode(".jpg", patch)[1].tobytes()


def run_case(face_px: int, expect_calls: int, label: str) -> bool:
    jpeg = crop_face(REAL)
    analyzer = CountingAnalyzer()
    chain = SimpleNamespace(analyzer=analyzer, available=True)
    sess = Session("t", chain, FusionConfig())
    frm = make_frame(jpeg, face_px)
    try:
        asyncio.run(sess._on_face(frm))
    except Exception as e:                          # noqa: BLE001
        print(f"[FAIL] {label}：_on_face 抛异常 {type(e).__name__}: {e}")
        return False
    ok = True
    if analyzer.calls != expect_calls:
        print(f"[FAIL] {label}：模型被调 {analyzer.calls} 次，期望 {expect_calls}")
        ok = False
    payload = sess._last_face if hasattr(sess, "_last_face") else {}
    return ok


def main() -> int:
    if not REAL.exists():
        print(f"[FAIL] 缺夹具 {REAL}")
        return 2
    ok = True

    # ① 86px：不许调模型，回包必须说清"没判"
    jpeg = crop_face(REAL)
    analyzer = CountingAnalyzer()
    sess = Session("t", SimpleNamespace(analyzer=analyzer, available=True), FusionConfig())
    captured: dict = {}
    orig = sess._maybe_demo

    def spy(payload, *a, **kw):                     # noqa: ANN001
        captured.update(payload)
        return orig(payload, *a, **kw)

    sess._maybe_demo = spy                          # type: ignore[assignment]
    asyncio.run(sess._on_face(make_frame(jpeg, 86)))
    if analyzer.calls != 0:
        print(f"[FAIL] 86px 人脸仍调了模型（{analyzer.calls} 次）")
        ok = False
    if captured.get("p_fake") is not None:
        print(f"[FAIL] 86px 人脸回包带了分数 {captured.get('p_fake')!r}")
        ok = False
    q = captured.get("quality") or {}
    if q.get("face_tier") != "too_small":
        print(f"[FAIL] 86px 的 face_tier={q.get('face_tier')!r}，期望 'too_small'")
        ok = False
    if str(SMALL_FACE_PX) not in str(captured.get("note", "")):
        print(f"[FAIL] note 没写清门槛：{captured.get('note')!r}")
        ok = False
    if sess.stats.faces_too_small != 1:
        print(f"[FAIL] faces_too_small={sess.stats.faces_too_small}，期望 1")
        ok = False

    # ② 200px：正常调一次（别把好脸也挡掉）
    analyzer2 = CountingAnalyzer()
    sess2 = Session("t2", SimpleNamespace(analyzer=analyzer2, available=True), FusionConfig())
    asyncio.run(sess2._on_face(make_frame(jpeg, 200)))
    if analyzer2.calls != 1:
        print(f"[FAIL] 200px 人脸调了模型 {analyzer2.calls} 次，期望 1")
        ok = False
    if sess2.stats.faces_too_small != 0:
        print(f"[FAIL] 200px 也被记了 faces_too_small")
        ok = False

    # ③ 门槛常量没被谁悄悄改小
    if SMALL_FACE_PX != 90:
        print(f"[FAIL] SMALL_FACE_PX={SMALL_FACE_PX}，契约是 90")
        ok = False

    print(f"{'PASS' if ok else 'FAIL'} {4 if ok else 3}/4 人脸过小不判（门槛 {SMALL_FACE_PX}px）")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
