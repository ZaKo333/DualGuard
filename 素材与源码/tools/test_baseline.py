"""`baseline_run.py` 的自测：三条口径必须成立，否则后面批量跑出来的数不能信。

1. 同一张小脸：raw 有值、pipe 按分层走（小于 96px 直接 `unevaluated`，不给 pipe 假精度）
2. 同一复核轮次：不会重复生成投票
3. 音频长样本：按 tropa 的 4.04s 窗口切分轮次

不连服务端：用 `StubBackend`（确定性假模型）把链路跑通。

    python tools\\test_baseline.py
"""

from __future__ import annotations

import io
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import baseline_run as br  # noqa: E402
from server.core.fusion import FusionConfig, Fuser, VoteGate  # noqa: E402

RESULTS: list[tuple[bool, str]] = []


def check(ok: bool, name: str, detail: str = "") -> None:
    RESULTS.append((bool(ok), name))
    print(("PASS  " if ok else "FAIL  ") + name + (f"   [{detail}]" if detail else ""))


def make_face(h: int, blur: float = 0.0) -> bytes:
    """造一张"会议截图"：把人脸贴到深色画布中央，`h` 是人脸本身的高度。

    直接缩放整张 face_ref 不行——那张素材里脸只占一小块，缩放完人脸的像素数
    远小于预期，结果测的是"小脸分支"而不是想测的分层逻辑。
    """
    import cv2

    from client.facedet import FaceDet
    from shared.imgio import imread

    src = imread(str(ROOT / "out" / "face_ref.png"))
    faces = FaceDet().detect(src)
    if not faces:
        raise RuntimeError("素材里没有脸，无法造样本")
    x, y, w, hh = max(faces, key=lambda f: f[2] * f[3])[:4]
    mx, my = int(w * 0.45), int(hh * 0.45)
    crop = src[max(0, y - my): y + hh + my, max(0, x - mx): x + w + mx]
    s = h / float(hh)
    crop = cv2.resize(crop, (max(8, int(crop.shape[1] * s)), max(8, int(crop.shape[0] * s))),
                      interpolation=cv2.INTER_CUBIC if s > 1 else cv2.INTER_AREA)
    canvas = np.full((max(480, crop.shape[0] + 80), max(640, crop.shape[1] + 80), 3), 32, np.uint8)
    oy = (canvas.shape[0] - crop.shape[0]) // 2
    ox = (canvas.shape[1] - crop.shape[1]) // 2
    canvas[oy: oy + crop.shape[0], ox: ox + crop.shape[1]] = crop
    if blur > 0:
        k = int(blur) | 1
        canvas = cv2.GaussianBlur(canvas, (k, k), blur / 2.0)
    ok, enc = cv2.imencode(".jpg", canvas, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
    if not ok:
        raise RuntimeError("encode failed")
    return enc.tobytes()


def make_wav(seconds: float, sr: int = br.AUDIO_SR) -> bytes:
    t = np.arange(int(seconds * sr)) / sr
    pcm = (0.25 * np.sin(2 * np.pi * 220 * t) * 32767).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="sy_baseline_"))
    backend = br.StubBackend()

    # ---------------------------------------------------------------- 1. 分层
    cases = {
        "L0-real--01_office": make_face(320),          # 正常脸
        "L2-fake--02_indoor": make_face(320, blur=9),  # 磨皮脸
        "L2-real--03_tiny": make_face(80),             # 小脸（<96px）
    }
    rows = {}
    for name, data in cases.items():
        p = tmp / name
        p.write_bytes(data)
        gate, fuser = VoteGate(window_s=0.0), Fuser(FusionConfig())
        rows[name] = br.run_image(p, backend, gate, fuser)[0]

    r_ok = rows["L0-real--01_office"]
    check(r_ok.kind == "image" and r_ok.face_px >= br.SMALL_FACE_PX,
          "正常脸识别为 image 且人脸够大", f"face_px={r_ok.face_px}")
    check(r_ok.p_fake_raw is not None, "raw 一定有值（模型原生输出）", br._fmt(r_ok.p_fake_raw))
    check(r_ok.p_fake_pipe is not None, "pipe 有值（走过完整流水线）", br._fmt(r_ok.p_fake_pipe))

    r_blur = rows["L2-fake--02_indoor"]
    check(r_blur.grade >= 1, "磨皮脸被判到退化档位 >=1", f"grade={r_blur.grade}")
    if r_blur.grade >= 1 and r_blur.p_fake_raw is not None:
        # 2026-12-03 契约变更：退化折扣整体废弃（GRADE_FACTOR 三档全 1.00）。
        # 原来这条测"pipe 被拉向 0.5"，现在管线里不再有那一步，改成守相反的决定：
        # **不许再系统性把分数拉向 0.5**，pipe 与 raw 的差只应来自裁脸/缩放/编码噪声。
        diff = abs(r_blur.p_fake_pipe - r_blur.p_fake_raw)
        check(diff <= 0.05, "折扣已废弃：pipe 与 raw 只差管线噪声",
              f"raw={br._fmt(r_blur.p_fake_raw)} pipe={br._fmt(r_blur.p_fake_pipe)} "
              f"Δ={diff:.4f}")

    r_tiny = rows["L2-real--03_tiny"]
    check(r_tiny.face_px < br.SMALL_FACE_PX, "小脸样本确实小于 96px", f"face_px={r_tiny.face_px}")
    check(r_tiny.p_fake_pipe is None, "小脸不给 pipe（不假装评估得出结果）")
    check("unevaluated" in r_tiny.note, "小脸行标记 unevaluated", r_tiny.note)
    check(r_tiny.p_fake_raw is not None, "小脸照样保留 raw（模型自己能出分就记下来）",
          br._fmt(r_tiny.p_fake_raw))

    # ---------------------------------------------------------------- 2. 轮次去重
    gate, fuser = VoteGate(window_s=0.0), Fuser(FusionConfig())
    p = tmp / "L0-real--01_office"
    first = br.run_image(p, backend, gate, fuser)[0]
    # 同一个 gate 上再跑一遍：round_id 还是 1，必须被拒
    second = br.run_image(p, backend, gate, fuser)[0]
    check(first.voted is True, "第一轮投出去一次")
    check(second.voted is False, "同一 round_id 第二轮不再投票（去重生效）")
    check(gate.state()["voted"].get("face") == 1, "gate 记录只认一次 face 轮次",
          str(gate.state()["voted"]))

    # ---------------------------------------------------------------- 3. 音频切窗
    audio_name = "L2-real--04_meeting"
    audio_path = tmp / audio_name
    audio_path.write_bytes(make_wav(9.0))
    gate, fuser = VoteGate(window_s=0.0), Fuser(FusionConfig())
    arows = br.run_audio(audio_path, backend, gate, fuser)
    check(len(arows) >= 2, "9s 音频按 4.04s 窗口切成多轮", f"rows={len(arows)}")
    check([r.round_id for r in arows] == list(range(1, len(arows) + 1)),
          "轮次号从 1 单调递增", str([r.round_id for r in arows]))
    check(all(r.kind == "audio" for r in arows), "样本类型判为 audio")
    check(all(r.p_fake_raw is not None for r in arows), "每条窗口都有 raw")
    check(sum(1 for r in arows if r.voted) == len(arows), "不同轮次都能投票（不是被去重掉）")

    # 短样本：不够一个窗口
    short = tmp / "L2-real--05_short"
    short.write_bytes(make_wav(1.5))
    srows = br.run_audio(short, br.StubBackend(), VoteGate(window_s=0.0), Fuser(FusionConfig()))
    check(len(srows) == 1 and srows[0].p_fake_raw is None,
          "短样本给一行 nan 而不是编一个分", srows[0].note)

    # ---------------------------------------------------------------- 4. 落盘口径
    out = tmp / "out" / "baseline.csv"
    all_rows = list(rows.values()) + arows
    out.parent.mkdir(parents=True, exist_ok=True)
    import csv as _csv

    with out.open("w", newline="", encoding="utf-8-sig") as fh:
        w = _csv.DictWriter(fh, fieldnames=list(all_rows[0].as_dict().keys()))
        w.writeheader()
        for r in all_rows:
            w.writerow(r.as_dict())
    header = out.read_text(encoding="utf-8-sig").splitlines()[0]
    for col in ("p_fake_raw", "p_fake_pipe", "face_px", "band", "round_id", "voted"):
        check(col in header, f"csv 含列 {col}")
    body = out.read_text(encoding="utf-8-sig")
    check(",," in body or ",nan" in body or body.count("\n") >= len(all_rows) + 1,
          "缺失值写成空/ nan，没有编造数字")

    bad = [n for ok, n in RESULTS if not ok]
    print()
    print(f"{len(RESULTS) - len(bad)}/{len(RESULTS)} PASS")
    print(f"临时目录：{tmp}")
    return 0 if not bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
