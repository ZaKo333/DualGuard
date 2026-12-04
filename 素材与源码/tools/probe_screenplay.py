"""模拟「比赛现场：屏幕上播 AI 人脸视频 → 被我们的链路采到」这一路，量判定头还认不认得出来。

现场链路（按 1 号 的实现）：屏幕内容 → 客户端截帧 960 宽 → JPEG q80 → 服务端取人脸补丁 → 判定头。
这里没有真摄像头、也没有真屏幕，用三级模拟逼近：

    v1 单次编码   AI 图贴进 1280×720 视频，mp4v 编一次解码   （= 播放器放视频，采到原始帧）
    v2 二次编码   v1 解出的帧再编一次                          （= OBS 录屏/虚拟摄像头，多一层转码）
    v3 拍屏       v2 解出的帧 + 轻微失焦 + 摩尔纹 + 噪声 + q60 （= 手机拍屏幕，最坏情况）

对照组：同一套链路处理 L0 真人帧（没有屏幕这一层），看分数有没有被"屏幕化"顶上去。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import score_generated as sg  # noqa: E402

sys.path.insert(0, str(sg.WS / "素材与源码/server/core/face"))
import generated_head as gh  # noqa: E402

OUT = sg.OUT_DIR
W, H, FPS = 1280, 720, 12
N_GEN = 36          # 每个变体测多少张生成图
N_REAL = 24         # 对照用多少真人帧


def compose(face_img, canvas_w=W, canvas_h=H, scale=1.0):
    """把方图放进 16:9 画面，按 scale 控制占屏高度、居中；背景用压暗的同图（像视频通话的背景虚化）。"""
    h, w = face_img.shape[:2]
    s = (canvas_h * scale) / h
    fw, fh = int(w * s), int(h * s)
    face = cv2.resize(face_img, (fw, fh), interpolation=cv2.INTER_AREA)
    bg = cv2.resize(face_img, (canvas_w // 8, canvas_h // 8), interpolation=cv2.INTER_AREA)
    bg = cv2.resize(bg, (canvas_w, canvas_h), interpolation=cv2.INTER_LINEAR)
    bg = (bg.astype(np.float32) * 0.35).astype(np.uint8)
    canvas = bg.copy()
    y0 = (canvas_h - fh) // 2
    x0 = (canvas_w - fw) // 2
    canvas[y0:y0 + fh, x0:x0 + fw] = face
    return canvas


def roundtrip_video(frames, tag):
    """编一段 mp4 再解回来，返回解码后的帧。"""
    tmp = OUT / f"_screenplay_{tag}.mp4"
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    vw = cv2.VideoWriter(str(tmp), fourcc, FPS, (W, H))
    if not vw.isOpened():
        raise RuntimeError("VideoWriter 打不开 mp4v")
    for f in frames:
        vw.write(f)
    vw.release()
    cap = cv2.VideoCapture(str(tmp))
    out = []
    while True:
        ok, fr = cap.read()
        if not ok:
            break
        out.append(fr)
    cap.release()
    try:
        tmp.unlink()
    except OSError:
        pass
    return out


def photoscreen(frame):
    """拍屏劣化：轻微失焦 + 摩尔纹 + 传感器噪声。"""
    f = cv2.GaussianBlur(frame, (0, 0), 0.9)
    h, w = f.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    grid = 255.0 + 9.0 * np.sin(xx * 1.35 + yy * 0.42)
    f = np.clip(f.astype(np.float32) + (grid - 255.0)[..., None] * 0.35, 0, 255).astype(np.uint8)
    rng = np.random.default_rng(0)
    f = np.clip(f.astype(np.float32) + rng.normal(0, 2.2, f.shape), 0, 255).astype(np.uint8)
    return f


def client_chain(frame):
    """客户端截帧链：整帧缩到 960 宽 → JPEG q80。"""
    h, w = frame.shape[:2]
    if w > 960:
        s = 960.0 / w
        frame = cv2.resize(frame, (960, int(h * s)), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
    return cv2.imdecode(buf, cv2.IMREAD_COLOR) if ok else frame


def score_frames(frames, det):
    sc, px = [], []
    for fr in frames:
        c = client_chain(fr)
        bx = det.detect(c)
        if not bx:
            continue
        p = sg.face_patch(c, max(bx, key=lambda b: b[2] * b[3]))
        if p is None:
            continue
        o = gh.analyze(sg.jpeg_roundtrip(p))
        if o["score"] is not None:
            sc.append(o["score"])
            px.append(min(p.shape[:2]))
    return np.array(sc, dtype=float), np.array(px, dtype=float)


def main():
    ok, why = gh.autoload("enforce")
    print("[head]", ok, why, flush=True)
    det = sg.FaceDet()

    gen = [r for r in sg.build_rows(0) if r["label"] == "gen"]
    rng = np.random.default_rng(7)
    pick = [gen[i] for i in rng.choice(len(gen), min(N_GEN, len(gen)), replace=False)]

    imgs = []
    for r in pick:
        img = sg.imread(r["path"])
        if img is not None:
            imgs.append(img)
    print(f"[gen] {len(imgs)} 张", flush=True)

    res = {}

    def record(name, frames):
        sc, px = score_frames(frames, det)
        if len(sc) == 0:
            res[name] = {"n": 0}
            return
        res[name] = {
            "n": int(len(sc)), "median": round(float(np.median(sc)), 3),
            "min": round(float(sc.min()), 3), "p05": round(float(np.percentile(sc, 5)), 3),
            "hit@0": f"{int((sc >= 0).sum())}/{len(sc)}",
            "patch_px_median": int(np.median(px)),
        }
        print(f"[{name}] n={len(sc)} 中位 {np.median(sc):+.2f} p05 {np.percentile(sc,5):+.2f} "
              f"min {sc.min():+.2f} 命中 {int((sc>=0).sum())}/{len(sc)} patch {int(np.median(px))}px",
              flush=True)

    record("s1.00_原图(不经屏幕)", imgs)
    for scale in (1.00, 0.65, 0.45, 0.32):
        frames1 = [compose(im, scale=scale) for im in imgs]
        tag = f"{scale:.2f}".replace(".", "")
        v1 = roundtrip_video(frames1, f"v1_{tag}")
        v2 = roundtrip_video(v1, f"v2_{tag}")
        record(f"s{scale:.2f}_单次编码", v1)
        record(f"s{scale:.2f}_二次编码", v2)
        if abs(scale - 1.00) < 1e-6:
            v3 = []
            for f in v2:
                ok2, buf = cv2.imencode(".jpg", photoscreen(f), [cv2.IMWRITE_JPEG_QUALITY, 60])
                if ok2:
                    v3.append(cv2.imdecode(buf, cv2.IMREAD_COLOR))
            record(f"s{scale:.2f}_拍屏", v3)

    # 对照：真人帧走同一条客户端链（不含屏幕层）
    rows = [r for r in sg.build_rows(0) if r["label"] == "real"]
    by = {}
    for r in rows:
        by.setdefault(r["clip"], []).append(r)
    picks = []
    for c, g in by.items():
        picks += g[:: max(1, len(g) // 4)][:4]
    picks = picks[:N_REAL]
    caps, reals = {}, []
    for r in picks:
        clip = r["clip"]
        if clip not in caps:
            caps[clip] = cv2.VideoCapture(str(sg.L0_DIR / clip))
        cap = caps[clip]
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(r["frame_idx"]))
        ok2, fr = cap.read()
        if ok2:
            reals.append(fr)
    for c in caps.values():
        c.release()
    sc, px = score_frames(reals, det)
    if len(sc):
        res["real_对照"] = {
            "n": int(len(sc)), "median": round(float(np.median(sc)), 3),
            "max": round(float(sc.max()), 3), "patch_px_median": int(np.median(px)),
        }
        print(f"[real 对照] n={len(sc)} 中位 {np.median(sc):+.2f} max {sc.max():+.2f} "
              f"patch {int(np.median(px))}px", flush=True)

    (OUT / "probe-screenplay.json").write_text(
        json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print("[done]", OUT / "probe-screenplay.json", flush=True)


if __name__ == "__main__":
    main()
