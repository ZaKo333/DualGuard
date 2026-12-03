"""「整脸生成」轴接入后，会在真人/生成图上各报什么？（离线状态分布）

只回答一个问题：把 `server/core/genlike.evaluate()` 挂进复核之后，
真人会不会被它误标、生成图在被压过之后还认不认得出来。

三组样本：
  real            L0 七条真人（会议链路原样）
  gen_png         生成图原图（PNG 4:4:4）
  gen_encoded     生成图走 JPEG90 + H.264 4:2:0（= 我们产品的真实输入路径）

用法：python tools/probe_genlike_states.py --gen-n 40
"""

from __future__ import annotations

import argparse
import collections
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from client.facedet import FaceDet  # noqa: E402
from probe_chan_hf import face_patch  # noqa: E402
from probe_chan_reencode import h264_roundtrip, jpeg_roundtrip  # noqa: E402
from server.core import genlike, spsl  # noqa: E402

WS = ROOT.parent
GEN_DIR = WS / "_对话与产物" / "模型" / "gen300"
L0_DIR = WS / "鉴真基线测试" / "视频" / "L0"


def ev_of(img: np.ndarray) -> dict:
    e = spsl.evidence(img)
    e["P1_hf_lf"] = spsl.features(img).get("P1_hf_lf")
    return e


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gen-n", type=int, default=40)
    args = ap.parse_args()

    cfg = genlike.config_from_baseline()
    print(f"判据：chan_hf>= {cfg.chan_hf_p95} 或 P1<={cfg.p1_p05}，且 lap_var>= {cfg.lap_var_min:.0f}（{cfg.note}）")

    det = FaceDet()
    groups: dict[str, list[dict]] = {"real": [], "gen_png": [], "gen_encoded": []}

    for v in sorted(L0_DIR.glob("L0-real--*-p*.mp4")):
        cap = cv2.VideoCapture(str(v))
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        for i in np.linspace(int(total * 0.2), int(total * 0.8), 8).astype(int):
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(i))
            ok, img = cap.read()
            if ok:
                got = face_patch(img, det)
                if got:
                    groups["real"].append(ev_of(got[0]))
        cap.release()

    for p in sorted(GEN_DIR.glob("g*.png"))[: args.gen_n]:
        img = cv2.imdecode(np.fromfile(str(p), dtype=np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            continue
        got = face_patch(img, det)
        if got:
            groups["gen_png"].append(ev_of(got[0]))
        enc = h264_roundtrip(jpeg_roundtrip(img))
        got2 = face_patch(enc, det)
        if got2:
            # face_patch() 返回 (补丁, 框)，这里只要补丁
            groups["gen_encoded"].append(ev_of(got2[0]))

    for name, rows in groups.items():
        if not rows:
            print(f"{name}: 无样本")
            continue
        states = collections.Counter(genlike.evaluate(r, cfg)["state"] for r in rows)
        chan = [r["chan_hf"] for r in rows if r.get("chan_hf") == r.get("chan_hf")]
        lap = [r["lap_var"] for r in rows if r.get("lap_var") == r.get("lap_var")]
        print(f"\n{name}  n={len(rows)}")
        print("  状态:", dict(states))
        if chan:
            print(f"  chan_hf 中位 {np.median(chan):.3f} / p95 {np.percentile(chan, 95):.3f}")
        if lap:
            print(f"  lap_var 中位 {np.median(lap):.0f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
