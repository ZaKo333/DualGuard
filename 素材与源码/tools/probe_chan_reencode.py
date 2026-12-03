"""同一批生成图，**经过我们真实的编码链路**再测色度高频比。

上一轮 `probe_chan_variants.py` 得到 V2/V3 的 AUC 0.998（分层后 0.958），好得不像话。
必须排除一个致命混淆：真人样本来自会议视频（H.264 4:2:0，色度分辨率被砍半），
而生成图是 PNG 4:4:4 —— 那么"色度高频"测到的可能只是"这段素材有没有被 4:2:0 压过"，
而不是"是不是生成的"。**如果真是这样，这条路在部署时必然失效**，因为假货到我们手里
也一定是压过的。

做法：对每张生成图依次做
  ① 原始 PNG；
  ② JPEG q90（我们客户端上传用的就是它，OpenCV 默认 4:2:0）；
  ③ 再叠一次 H.264（CRF23、yuv420p，模拟会议侧再压一遍）；
每种都裁"脸+22% 边距"再算 V2/V3。

用法：python tools/probe_chan_reencode.py --gen-n 45
"""

from __future__ import annotations

import argparse
import statistics as st
import subprocess
import sys
import tempfile
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from client.facedet import FaceDet  # noqa: E402
from probe_chan_hf import auc, face_patch, stratified_auc  # noqa: E402
from probe_chan_variants import variants  # noqa: E402

WS = ROOT.parent
GEN_DIR = WS / "_对话与产物" / "模型" / "gen300"
L0_DIR = WS / "鉴真基线测试" / "视频" / "L0"

try:
    import imageio_ffmpeg

    FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
except Exception:                                     # pragma: no cover
    FFMPEG = ""


def jpeg_roundtrip(img: np.ndarray, q: int = 90) -> np.ndarray:
    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), q])
    return cv2.imdecode(buf, cv2.IMREAD_COLOR) if ok else img


def h264_roundtrip(img: np.ndarray, crf: int = 23) -> np.ndarray:
    """走一次 H.264 4:2:0（会议侧的真实编码）。没有 ffmpeg 就原样返回。"""
    if not FFMPEG:
        return img
    with tempfile.TemporaryDirectory() as td:
        src, dst = Path(td) / "in.png", Path(td) / "out.mp4"
        # x264 + yuv420p 要求宽高都是偶数，奇数列的补丁会让 ffmpeg 直接写不出 moov
        # （报错是 VideoCapture 端的 "moov atom not found"，看着像读取问题，其实是编码失败）
        h, w = img.shape[:2]
        even = cv2.copyMakeBorder(img, 0, h % 2, 0, w % 2, cv2.BORDER_REPLICATE)
        cv2.imwrite(str(src), even)
        cmd = [FFMPEG, "-y", "-loglevel", "error", "-i", str(src), "-c:v", "libx264",
               "-crf", str(crf), "-pix_fmt", "yuv420p", str(dst)]
        r = subprocess.run(cmd, check=False, capture_output=True)
        if r.returncode != 0 or not dst.exists():
            return img
        cap = cv2.VideoCapture(str(dst))
        ok, frame = cap.read()
        cap.release()
        return frame if ok else img


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gen-n", type=int, default=45)
    args = ap.parse_args()

    det = FaceDet()
    print(f"ffmpeg: {'有' if FFMPEG else '无（跳过 H.264）'}")

    arms = {"原图PNG": [], "JPEG90": [], "JPEG90+H264": []}
    for p in sorted(GEN_DIR.glob("g*.png"))[: args.gen_n]:
        img = cv2.imdecode(np.fromfile(str(p), dtype=np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            continue
        for name, im in (("原图PNG", img),
                         ("JPEG90", jpeg_roundtrip(img)),
                         ("JPEG90+H264", h264_roundtrip(jpeg_roundtrip(img)))):
            got = face_patch(im, det)
            if got:
                arms[name].append(variants(got[0]))

    real: list[dict] = []
    vids = sorted(L0_DIR.glob("L0-real--*-p*.mp4"))
    per = max(4, 60 // max(1, len(vids)))
    for v in vids:
        cap = cv2.VideoCapture(str(v))
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if total <= 0:
            cap.release()
            continue
        for i in np.linspace(int(total * 0.15), int(total * 0.85), per).astype(int):
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(i))
            ok, img = cap.read()
            if not ok:
                continue
            got = face_patch(img, det)
            if got:
                real.append(variants(got[0]))
        cap.release()

    print(f"真人 {len(real)} 帧（会议 H.264 4:2:0 原始流）\n")
    print(f"{'臂':14s} {'样本':>5s} {'真人中位':>10s} {'生成中位':>10s} {'AUC':>8s} {'分层后':>8s}")
    for name, rows in arms.items():
        if not rows:
            continue
        for key in ("V2_chromaFlat", "V3_chromaHfLf"):
            g = [r[key] for r in rows]
            rl = [r[key] for r in real]
            print(f"{name + '/' + key[:6]:14s} {len(g):5d} {st.median(rl):10.4f} "
                  f"{st.median(g):10.4f} {auc(g, rl):8.4f} {stratified_auc(g, rl, (g, rl)):8.4f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
