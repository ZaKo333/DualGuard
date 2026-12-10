"""录一条"分段的真人样本"：一人一条，4 段话，段间 5 秒。

和 `record_clip.py` 的区别：这个工具是**给被录的人念的**，所以它管节奏——

    准备 3s → 说第 1/4 段 6s → 停 5s → 说第 2/4 段 6s → … → 结束

同时把每一段的起止秒数写进 json（相对录制起点），后期切段不用靠肉眼找。

为什么一人一条、不连录：标定要按人分组（同一个人的片段不能同时出现在训练集
和评测集里），一条视频里塞两个人，后期切不干净就成了"数据泄漏"。

用法：

    # 张三，第 1 位，原始档（L0，不对画面做任何处理）
    python tools\\record_take.py --person 张三 --index 01 --grade L0

    # 段长/间隔换一下（默认 4 段 × 6s、间隔 5s、准备 3s）
    python tools\\record_take.py --person 李四 --index 02 --segments 4 --seg 8 --gap 5

    # 只录 1 段（有人只肯说一句时）
    python tools\\record_take.py --person 王五 --index 03 --segments 1 --seg 10

录完会打印下一句该做什么（换人 / 重录），并且做三件自检：
时长够不够、音频峰值是不是太低（等于没出声）、画面里人脸像素够不够。
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tools.record_clip import AUDIO_SR, VIDEO_DIR, find_hwnd, record_audio, record_video  # noqa: E402


def face_px_in(mp4: Path) -> tuple[int, str]:
    """量一下录出来的画面里人脸多大——太小的话这条样本没有判别价值。"""
    try:
        import cv2

        from server.core.facecrop import FaceCropper

        cap = cv2.VideoCapture(str(mp4))
        fc = FaceCropper()
        best = 0
        for _ in range(30):
            ok, frame = cap.read()
            if not ok:
                break
            box = fc.detect(frame)
            if box:
                best = max(best, min(int(box[2]), int(box[3])))
        cap.release()
        return best, ""
    except Exception as e:  # noqa: BLE001
        return 0, f"{type(e).__name__}: {e}"


def audio_stats(wav: Path) -> dict:
    """量整条 wav 的真实电平。

    `record_audio` 只给峰值，而峰值会被一次瞬态（会议提示音、切流）顶到 1.0，
    容易吓人也容易误导。这里补两个更有用的数：整条 rms 和削波比例。
    """
    try:
        import wave

        import numpy as np

        with wave.open(str(wav)) as w:
            n, sr = w.getnframes(), w.getframerate()
            a = np.frombuffer(w.readframes(n), dtype=np.int16).astype(np.float32) / 32768.0
        if not a.size:
            return {"rms_dbfs": None, "clip_pct": None}
        rms = float(np.sqrt((a**2).mean()))
        return {
            "rms_dbfs": round(20 * np.log10(rms + 1e-12), 1),
            "clip_pct": round(float((np.abs(a) > 0.999).mean()) * 100, 3),
            "samples": int(a.size),
            "sr": sr,
        }
    except Exception as e:  # noqa: BLE001
        return {"rms_dbfs": None, "clip_pct": None, "stats_error": f"{type(e).__name__}: {e}"}


def main() -> int:
    ap = argparse.ArgumentParser(description="录一条分段真人样本（一人一条，自动分段计时）")
    ap.add_argument("--person", required=True, help="被录的人（写进文件名和备注）")
    ap.add_argument("--index", default="01", help="编号，用于排序（默认 01）")
    ap.add_argument("--grade", default="L0", help="档位：L0 原始 / L1 轻美颜 / L2 重美颜（默认 L0）")
    ap.add_argument("--kind", default="real", choices=["real", "fake"], help="真样本还是假样本")
    ap.add_argument("--scene", default="office", help="场景（写进文件名，默认 office）")
    ap.add_argument("--segments", type=int, default=4)
    ap.add_argument("--seg", type=float, default=6.0, help="每段秒数（默认 6）")
    ap.add_argument("--gap", type=float, default=5.0, help="段间静默秒数（默认 5）")
    ap.add_argument("--lead", type=float, default=3.0, help="开始前准备秒数（默认 3）")
    ap.add_argument("--tail", type=float, default=2.0, help="结束后的收尾秒数（默认 2）")
    ap.add_argument("--title", default=None, help="窗口标题片段（默认找标题含「会议」的）")
    ap.add_argument("--hwnd", type=int, default=None)
    ap.add_argument("--fps", type=float, default=12.0)
    ap.add_argument("--max-width", type=int, default=1280)
    ap.add_argument("--device", default="")
    ap.add_argument("--no-cue", action="store_true", help="不开提示窗（自己掐表时用）")
    ap.add_argument("--scripts", default=None,
                    help="话术文件（空行分隔，每段一条）；给了就把稿子显示在提示窗里")
    ap.add_argument("--out-dir", type=Path, default=None,
                    help="输出目录（默认 鉴真基线测试\\视频\\{档位}，按 README 的目录约定）")
    args = ap.parse_args()

    # 默认就用仓库里那份"四段话术"——省得每条命令都敲一长串路径。
    if args.scripts is None:
        default_scripts = ROOT.parent / "鉴真基线测试" / "话术-四段.txt"
        if default_scripts.exists():
            args.scripts = default_scripts

    total = args.lead + args.segments * args.seg + args.gap * max(0, args.segments - 1) + args.tail
    name = f"{args.grade}-{args.kind}--{args.index}_{args.scene}-{args.person}"
    # 目录按 `鉴真基线测试\README.md` 的约定放：视频\{档位}\，别都堆在 视频\ 根下。
    out_dir: Path = args.out_dir or (VIDEO_DIR / args.grade)
    out_dir.mkdir(parents=True, exist_ok=True)

    hwnd, wtitle = find_hwnd(args.title, args.hwnd)
    if not hwnd:
        print("[FAIL] 没找到会议窗口。先用 tools\\probe_windows.py --filter 会议 看有哪些窗口", file=sys.stderr)
        return 2

    print(f"窗口 hwnd={hwnd} 「{wtitle}」")
    print(f"本次 {total:.1f}s：准备 {args.lead:.0f}s + {args.segments} 段 × {args.seg:.0f}s"
          f" + 间隔 {args.gap:.0f}s×{args.segments - 1} + 收尾 {args.tail:.0f}s")
    print(f"输出 {out_dir}\\{name}.mp4 / .wav / .json")
    print("提示窗马上弹出——照着它念，别念太快。\n")

    mp4 = out_dir / f"{name}.mp4"
    wav = out_dir / f"{name}.wav"
    meta_path = out_dir / f"{name}.json"

    cue = None
    if not args.no_cue:
        try:
            cue_args = [sys.executable, str(ROOT / "tools" / "cue_window.py"),
                        "--segments", str(args.segments), "--seg", str(args.seg),
                        "--gap", str(args.gap), "--lead", str(args.lead)]
            if args.scripts:
                cue_args += ["--scripts", str(args.scripts)]
            cue = subprocess.Popen(cue_args, cwd=str(ROOT))
        except Exception as e:  # noqa: BLE001
            print(f"[WARN] 提示窗没起来（{e}），自己掐表", file=sys.stderr)

    stop = threading.Event()
    aud: dict = {}
    vid: dict = {}
    t0 = time.perf_counter()
    th_a = threading.Thread(
        target=lambda: aud.update(record_audio(args.device, wav, total, stop)), daemon=True
    )
    th_a.start()
    vid = record_video(hwnd, mp4, total, args.fps, args.max_width)
    stop.set()
    th_a.join(timeout=10.0)

    segs = []
    t = args.lead
    for i in range(args.segments):
        segs.append({"index": i + 1, "start_s": round(t, 2), "end_s": round(t + args.seg, 2)})
        t += args.seg + args.gap

    fpx, ferr = face_px_in(mp4)
    astat = audio_stats(wav)
    meta = {
        "name": name,
        "person": args.person,
        "kind": args.kind,
        "grade": args.grade,
        "scene": args.scene,
        "recorded_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "seconds": round(time.perf_counter() - t0, 2),
        "plan": {"lead": args.lead, "seg": args.seg, "gap": args.gap,
                 "segments": args.segments, "tail": args.tail},
        "segments": segs,
        "window": {"hwnd": hwnd, "title": wtitle},
        "video": {**vid, "fps_requested": args.fps, "file": mp4.name},
        "audio": {**aud, **astat, "file": wav.name},
        "face_px": fpx,
        "note": f"{args.person}/{args.scene}/{args.grade}",
    }
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n== 自检 ==")
    print(f"  时长 {meta['seconds']:.1f}s（计划 {total:.1f}s）")
    peak = aud.get("peak_dbfs")
    rms = astat.get("rms_dbfs")
    clip = astat.get("clip_pct")
    print(f"  音频 峰值 {peak} dBFS / 平均 {rms} dBFS / 削波 {clip}%  设备 {aud.get('device')}")
    print(f"  人脸 {fpx}px" + (f"（量不出来：{ferr}）" if ferr else ""))
    bad = []
    # 判"太轻"看平均电平，不看峰值：峰值会被会议提示音顶到 1.0，平均才是"人到底说没说话"。
    if rms is not None and rms < -45:
        bad.append(f"音频太轻（平均 {rms} dBFS）：让对方把麦克风拉近，或会议里把音量调高，别靠我们放大")
    if clip is not None and clip > 0.05:
        bad.append(f"音频削波 {clip}%：会议播放音量调小一档，削过的波形没法定标")
    if fpx and fpx < 160:
        bad.append(f"人脸只有 {fpx}px（< 160）：让这一路的画面再放大一点，或让对方坐近")
    if vid.get("error"):
        bad.append(f"视频：{vid['error']}")
    if bad:
        print("\n  [需要重录]")
        for b in bad:
            print(f"   - {b}")
    else:
        print("  [OK] 这条可以用")

    if cue is not None:
        try:
            cue.wait(timeout=5)
        except Exception:  # noqa: BLE001
            cue.terminate()

    # index 允许带字母后缀（02b = 同一人的第二遍），所以不能直接 int()
    digits = "".join(ch for ch in str(args.index) if ch.isdigit())
    suffix = str(args.index)[len(digits):]
    nxt = f"{int(digits) + 1:0{max(2, len(digits))}d}{suffix}" if digits else str(args.index)
    print(f"\n下一条：换人就说 --person 新名字 --index {nxt}；"
          f"同一个人重录就加 --index {args.index}b")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
