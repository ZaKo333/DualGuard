"""录制器：抓会议窗口画面 + 抓整机回环音频，落成一份可复跑的样本。

产出三个文件（同名前缀）：

    L2-fake-comfyui-01_office.mp4    画面（mp4v，无音轨）
    L2-fake-comfyui-01_office.wav    声音（16k 单声道 PCM16）
    L2-fake-comfyui-01_office.json   元信息（时长/帧率/窗口/设备/备注）

为什么不合成一条带音轨的 mp4：本机没有 ffmpeg，`av` 也没装在运行环境里。
分成 mp4 + wav 之后，`tools/baseline_run.py` 能直接读，播片时用播放器对一下时间轴就行；
强行合成反而要额外依赖，采集中途崩一次就白录。

命名按 `鉴真基线测试/README.md` 的约定：
    L{档位}-{real|fake}-{工具}-{编号}_{场景}
档位 L0 全关 / L1 磨皮 20~30 / L2 磨皮 50~60 / L3 磨皮 80~100+美白 / L4 L2+降噪。
真实样本工具位留空（`L0-real--01_office`）。

用法：

    # 抓 30 秒，自动挑标题含"快速会议"的窗口
    python tools\\record_clip.py --title 快速会议 --seconds 30 \\
        --name L0-real--01_office --note "对面未开美颜"

    # 已经知道 hwnd，直接指定；先列一下有哪些窗口
    python tools\\probe_windows.py --filter 会议
    python tools\\record_clip.py --hwnd 10096008 --seconds 30 --name L2-real--02_office

    # 只录音（画面不方便录时）
    python tools\\record_clip.py --no-video --seconds 20 --name L2-real--03_voice

录完会打印一份自检：帧数/实测帧率/音频秒数/峰值 dBFS。
峰值长期低于 -50 dBFS 说明会议当时没在出声，这段样本该重录。
"""

from __future__ import annotations

import argparse
import json
import queue
import sys
import threading
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

VIDEO_DIR = ROOT.parent / "鉴真基线测试" / "视频"
AUDIO_SR = 16000
AUDIO_CHUNK_MS = 100


# ---------------------------------------------------------------------------- 视频


def precheck(hwnd: int, min_mean: float = 60.0, min_face_px: int = 60) -> dict:
    """开录前先抢一帧，确认"是真的有画面、画面里真的有人"。

    为什么必须做：2026-12-03 录 H3 样本时对方摄像头没开，WGC 抓到的是
    「等待主持人开启视频」占位图（855×936、mean 34.5、std≈0.5），180 秒全白录，
    而且自检报告只看帧数/尺寸/音频电平——那三项全部"正常"，没人会起疑。

    判据故意宽松：只挡"黑屏/占位图/明显没人"这三种，不挡"人太远太小"
    （那是采样设计问题，不是录制故障，应该录下来再看）。
    """
    import cv2
    from windows_capture import WindowsCapture
    from client.facedet import FaceDet

    # 抢一帧：WindowsCapture 是异步回调，用 Event 等第一帧（最多 3 秒）
    box: dict = {}
    got = threading.Event()

    cap = WindowsCapture(cursor_capture=False, draw_border=False, window_hwnd=hwnd)

    @cap.event
    def on_frame_arrived(frame, capture_control):  # noqa: ANN001
        if not got.is_set():
            box["bgr"] = np.ascontiguousarray(frame.frame_buffer[:, :, :3]).copy()
            got.set()
        capture_control.stop()

    @cap.event
    def on_closed():
        got.set()

    try:
        cap.start()
    except Exception as e:  # noqa: BLE001
        # 有些窗口（例如 242×36 的小工具条）WGC 建不出 GraphicsCaptureItem，
        # 这不是"画面没人"，是"这个窗口不能抓"——分开报，别让人去开摄像头。
        return {"ok": False, "reason": f"这个窗口抓不了：{type(e).__name__}: {e}"}
    finally:
        got.wait(timeout=3.0)

    bgr = box.get("bgr")
    if bgr is None:
        return {"ok": False, "reason": "抢帧失败（窗口最小化或不可见）"}
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    mean = float(gray.mean())
    std = float(gray.std())

    faces = FaceDet().detect(bgr) or []
    face_px = max((min(f[2], f[3]) for f in faces), default=0)

    # 判据以"有没有脸"为主、亮度只作解释：
    # 会议界面本身很暗（合成靶子 mean 40 但有脸），而"等待开启视频"占位图
    # 是 mean 37 且一张脸都没有——真正要挡的是后者，不是"暗"。
    if face_px >= min_face_px:
        ok, reason = True, ""
    elif mean < min_mean:
        ok, reason = False, (f"画面太暗且找不到脸（mean {mean:.1f} < {min_mean:.0f}），"
                             "多半是没开摄像头/占位图")
    else:
        ok, reason = False, f"画面里找不到脸（最大短边 {face_px}px < {min_face_px}），对方可能不在镜头前"
    return {"ok": ok, "mean": round(mean, 1), "std": round(std, 1),
            "face_px": face_px, "faces": len(faces), "reason": reason}


def record_video(hwnd: int, out_path: Path, seconds: float, fps: float, max_width: int) -> dict:
    """抓窗口画面写 mp4。返回统计信息。"""
    import cv2
    from windows_capture import WindowsCapture

    writer: list = [None]
    stats = {"frames": 0, "size": None, "error": ""}
    interval_ms = max(int(1000 / max(fps, 1.0)), 16)
    stop_at = time.perf_counter() + seconds
    done = threading.Event()

    cap = WindowsCapture(
        cursor_capture=False,
        draw_border=False,
        window_hwnd=hwnd,
        minimum_update_interval=interval_ms,
    )

    @cap.event
    def on_frame_arrived(frame, capture_control):  # noqa: ANN001
        if time.perf_counter() >= stop_at:
            capture_control.stop()
            return
        bgr = np.ascontiguousarray(frame.frame_buffer[:, :, :3])
        h, w = bgr.shape[:2]
        if w > max_width:
            # 录制阶段就缩到和线上一致，别让样本比线上清楚一个台阶
            nh = int(round(h * max_width / w))
            bgr = cv2.resize(bgr, (max_width, nh), interpolation=cv2.INTER_AREA)
        if writer[0] is None:
            fourcc = cv2.VideoWriter_fourcc(*"mp4v")
            writer[0] = cv2.VideoWriter(str(out_path), fourcc, fps, (bgr.shape[1], bgr.shape[0]))
            stats["size"] = (int(bgr.shape[1]), int(bgr.shape[0]))
        writer[0].write(bgr)
        stats["frames"] += 1

    @cap.event
    def on_closed():
        done.set()

    try:
        cap.start()
    except Exception as e:  # noqa: BLE001
        stats["error"] = f"{type(e).__name__}: {e}"
    finally:
        done.set()
        if writer[0] is not None:
            writer[0].release()
    return stats


# ---------------------------------------------------------------------------- 音频


def record_audio(device_hint: str, out_path: Path, seconds: float, stop: threading.Event) -> dict:
    """录整机回环，写 16k 单声道 wav。"""
    import soundcard as sc

    from shared.audio_devices import pick_loopback

    pick = pick_loopback(device_hint)
    mic = sc.get_microphone(str(pick.device.name), include_loopback=True)
    frames: list[np.ndarray] = []
    peak = 0.0
    t_end = time.perf_counter() + seconds
    with mic.recorder(samplerate=AUDIO_SR, channels=1) as rec:
        while time.perf_counter() < t_end and not stop.is_set():
            chunk = rec.record(numframes=int(AUDIO_SR * AUDIO_CHUNK_MS / 1000))
            mono = np.asarray(chunk).reshape(-1)
            frames.append(mono)
            if mono.size:
                peak = max(peak, float(np.max(np.abs(mono))))
    pcm = np.concatenate(frames) if frames else np.zeros(0, np.float32)
    pcm16 = (np.clip(pcm, -1.0, 1.0) * 32767.0).astype(np.int16)
    with wave.open(str(out_path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(AUDIO_SR)
        w.writeframes(pcm16.tobytes())
    return {
        "device": str(pick.device.name),
        "pick_note": pick.note,
        "samples": int(pcm16.size),
        "seconds": round(pcm16.size / AUDIO_SR, 2),
        "peak_dbfs": round(20 * np.log10(peak) if peak > 1e-9 else -120.0, 1),
    }


# ---------------------------------------------------------------------------- CLI


def find_hwnd(title: str | None, hwnd: int | None) -> tuple[int, str]:
    if hwnd:
        return hwnd, ""
    from tools.probe_windows import enum_windows

    wins = enum_windows()
    if title:
        hits = [w for w in wins if title.lower() in (w.title or "").lower()]
    else:
        hits = [w for w in wins if "会议" in (w.title or "") or "meeting" in (w.title or "").lower()]
    if not hits:
        raise SystemExit(f"[FAIL] 没找到窗口（--title {title!r}）。先跑 tools\\probe_windows.py --filter 会议")
    best = max(hits, key=lambda w: (w.rect[2] - w.rect[0]) * (w.rect[3] - w.rect[1]))
    return best.hwnd, best.title


def main() -> int:
    ap = argparse.ArgumentParser(description="录制会议窗口 + 回环音频，产出基线样本三件套")
    ap.add_argument("--name", default="", help="样本名（不带扩展名），留空则用时间戳")
    ap.add_argument("--title", default=None, help="窗口标题片段（默认找标题含「会议」的）")
    ap.add_argument("--hwnd", type=int, default=None)
    ap.add_argument("--seconds", type=float, default=30.0)
    ap.add_argument("--fps", type=float, default=12.0)
    ap.add_argument("--max-width", type=int, default=1280, help="录制时缩到这个宽度以内（默认 1280）")
    ap.add_argument("--no-video", action="store_true")
    ap.add_argument("--no-audio", action="store_true")
    ap.add_argument("--device", default="", help="回环设备名片段，留空=默认扬声器")
    ap.add_argument("--note", default="")
    ap.add_argument("--out-dir", type=Path, default=VIDEO_DIR)
    ap.add_argument("--skip-precheck", action="store_true",
                    help="跳过开录前的内容预检（默认会先抢一帧，暗屏/没人就拒绝录）")
    args = ap.parse_args()

    name = args.name or time.strftime("clip-%Y%m%d-%H%M%S")
    args.out_dir.mkdir(parents=True, exist_ok=True)
    mp4 = args.out_dir / f"{name}.mp4"
    wav = args.out_dir / f"{name}.wav"
    meta_path = args.out_dir / f"{name}.json"

    hwnd, wtitle = (0, "") if args.no_video else find_hwnd(args.title, args.hwnd)
    if not args.no_video:
        print(f"录制窗口 hwnd={hwnd} 「{wtitle}」 {args.seconds:.0f}s @ {args.fps}fps")
        if not args.skip_precheck:
            chk = precheck(hwnd)
            if chk.get("ok"):
                print(f"  [预检通过] 亮度 {chk.get('mean')} / 标准差 {chk.get('std')} / "
                      f"人脸 {chk.get('face_px')}px（{chk.get('faces')} 张）")
            else:
                print(f"  [预检失败] {chk.get('reason')}")
                print("  未开始录制（不要浪费 3 分钟；确认对方开了摄像头再跑，"
                      "或用 --skip-precheck 强制录）")
                return 2

    stop = threading.Event()
    aud: dict = {}
    vid: dict = {}
    t0 = time.perf_counter()

    th_a = None
    if not args.no_audio:
        th_a = threading.Thread(
            target=lambda: aud.update(record_audio(args.device, wav, args.seconds, stop)),
            daemon=True,
        )
        th_a.start()

    if not args.no_video:
        vid = record_video(hwnd, mp4, args.seconds, args.fps, args.max_width)
    else:
        time.sleep(args.seconds)

    stop.set()
    if th_a is not None:
        th_a.join(timeout=10.0)

    meta = {
        "name": name,
        "recorded_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "seconds": round(time.perf_counter() - t0, 2),
        "note": args.note,
        "window": {"hwnd": hwnd, "title": wtitle},
        "video": {**vid, "fps_requested": args.fps, "file": mp4.name if not args.no_video else ""},
        "audio": {**aud, "file": wav.name if not args.no_audio else ""},
    }
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n== 录制自检 ==")
    if not args.no_video:
        size = vid.get("size") or (0, 0)
        fps_real = (vid.get("frames", 0) / max(meta["seconds"], 1e-6))
        print(f"  画面 {size[0]}x{size[1]}  帧 {vid.get('frames')}  实测 {fps_real:.1f}fps  {mp4.name}")
        if vid.get("error"):
            print(f"  [FAIL] 视频：{vid['error']}")
    if not args.no_audio:
        print(f"  音频 {aud.get('seconds')}s  peak {aud.get('peak_dbfs')}dBFS  设备 {aud.get('device')}")
        if (aud.get("peak_dbfs") or -120) < -50:
            print("  [WARN] 峰值低于 -50dBFS：会议当时可能没在出声，这段建议重录")
    print(f"  元信息 {meta_path.name}")

    problems = [v.get("error") for v in (vid,) if v.get("error")]
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
