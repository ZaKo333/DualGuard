"""客户端主程序（无界面内核）—— 抓窗口 + 抓回环音频 + 实时上报 + 收分数。

这个文件既是 GUI 的内核，也能单独跑：加 `--headless` 就变成命令行实时监控，
方便在没有界面/PySide6 还没装好时先验证链路。

    python -m client.app --hwnd 123456 --headless
    python -m client.app --title "腾讯会议" --headless --seconds 30
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from client.capture import AudioSource, CaptureStats, VideoSource  # noqa: E402
from client.wsclient import LinkStats, ServerLink  # noqa: E402
from shared.config import get, load_client  # noqa: E402


def find_hwnd(title_substr: str) -> tuple[int | None, str]:
    """按标题子串找窗口，返回 (hwnd, 描述)。找不到返回 (None, 原因)。"""
    from tools.probe_windows import enum_windows

    wins = enum_windows()
    if not title_substr:
        return None, "未指定标题（--title/--hwnd 二选一）"
    hit = [w for w in wins if title_substr.lower() in (w.title or "").lower()]
    if not hit:
        return None, f"没有标题包含 '{title_substr}' 的可见窗口"
    hit.sort(key=lambda w: w.area, reverse=True)
    w = hit[0]
    return w.hwnd, f"{w.exe} · {w.title[:40]}"


class App:
    def __init__(self, cfg: dict, hwnd: int | None) -> None:
        self.cfg = cfg
        self.hwnd = hwnd
        self.video_q: asyncio.Queue = asyncio.Queue(maxsize=4)
        self.audio_q: asyncio.Queue = asyncio.Queue(maxsize=8)
        self.video: VideoSource | None = None
        self.audio: AudioSource | None = None
        self.link: ServerLink | None = None
        self.stop = asyncio.Event()
        self.last: dict = {}
        self.alerts = 0
        self.last_face_p: float | None = None
        self.face_note = ""
        self.audio_level: float | None = None
        self.fused_level: str | None = None
        self.fused_state: str | None = None

    # ---------------------------------------------------------------- 生命周期

    async def run(self, seconds: float = 0.0) -> int:
        loop = asyncio.get_running_loop()
        cap = self.cfg.get("capture", {}) or {}
        aud = self.cfg.get("audio", {}) or {}

        roi = get(self.cfg, "capture.roi")
        roi_t = tuple(int(v) for v in roi) if roi else None

        self.video = VideoSource(
            hwnd=self.hwnd,
            fps=float(get(self.cfg, "capture.fps", 12)),
            roi=roi_t,  # type: ignore[arg-type]
            max_width=int(get(self.cfg, "capture.max_width", 960)),
            quality=int(get(self.cfg, "capture.jpeg_quality", 80)),
            # 调试 CLI 过去只传四项，与人脸补丁/锐化相关的开关全留在默认值上，
            # 于是"改 yaml → 用 client.app 验证"永远验不出效果（2026-12-03 踩过）。
            # 这里补齐，保证 app / ui 两条路径读同一套开关。
            face_patch=bool(get(self.cfg, "capture.face_patch", True)),
            face_sharpen=float(get(self.cfg, "capture.face_sharpen", 0.0)),
            sharpen_min_face_px=int(get(self.cfg, "capture.sharpen_min_face_px", 160)),
            min_face_px=int(get(self.cfg, "capture.min_face_px", 90)),
            tiny_face_px=int(get(self.cfg, "capture.tiny_face_px", 160)),
            detect_every=int(get(self.cfg, "capture.detect_every", 3)),
            # 手动框选：归一化 x,y,w,h（0~1）。给了就等于锁定，不再自动定位。
            roi_norm=(
                tuple(float(v) for v in _rn) if (_rn := get(self.cfg, "capture.roi_norm")) else None
            ),
        )
        if str(get(self.cfg, "audio.backend", "loopback")).lower() != "none":
            self.audio = AudioSource(device_hint=str(get(self.cfg, "audio.device", "") or ""))

        self.link = ServerLink(
            str(get(self.cfg, "server.url", "ws://127.0.0.1:8000/ws/session")),
            str(get(self.cfg, "server.token", "") or ""),
            fps=float(get(self.cfg, "capture.fps", 12)),
            roi=roi_t,  # type: ignore[arg-type]
            max_width=int(get(self.cfg, "capture.max_width", 960)),
            on_hello=self._on_hello,
            on_score=self._on_score,
        )

        self.video.start(loop, self.video_q)
        # 客户端侧"生效阈值"也打一次：调参最常见的误会是"我改了 yaml 但没生效"，
        # 而 app/ui 两条路径过去读的开关不一致（2026-12-03 踩过），打出来最快。
        print(f"[client] 生效参数 fps={self.video.fps:g} max_width={self.video.max_width} "
              f"jpeg_quality={self.video.quality} face_patch={self.video.face_patch} "
              f"face_sharpen={self.video.face_sharpen:g} "
              f"sharpen_min_face_px={self.video.sharpen_min_face_px} "
              f"min_face_px={self.video.min_face_px} tiny_face_px={self.video.tiny_face_px} "
              f"detect_every={self.video.detect_every}", flush=True)
        if self.audio:
            self.audio.start(loop, self.audio_q)

        link_task = asyncio.create_task(self.link.run(self.video_q, self.audio_q, self.stop))
        reporter = asyncio.create_task(self._report(seconds))
        try:
            await reporter
        finally:
            self.stop.set()
            link_task.cancel()
            self.video.stop()
            if self.audio:
                self.audio.stop()
            await asyncio.sleep(0.2)
        return 0

    # ---------------------------------------------------------------- 回调

    def _on_hello(self, hello: dict) -> None:
        print(f"[link] 已连接 sid={hello.get('sid')} 人脸后端={hello.get('face_backend')} "
              f"可用={hello.get('face_available')} demo={hello.get('demo')}")

    def _on_score(self, obj: dict) -> None:
        self.last = obj
        face = obj.get("face") or {}
        audio = obj.get("audio") or {}
        fused = obj.get("fused") or {}
        # 人脸帧与音频帧的回包是交替来的，必须分开记，否则界面会一直闪 None
        if face.get("p_fake") is not None or face.get("note"):
            self.last_face_p = face.get("p_fake")
            self.face_note = str(face.get("note") or "")
        if audio.get("level_dbfs") is not None:
            self.audio_level = audio.get("level_dbfs")
        prev_state = self.fused_state
        if fused.get("state"):
            self.fused_level = fused.get("level")
            self.fused_state = fused.get("state")
        if fused.get("state") == "gated" and prev_state != "gated":
            # 只在这条消息**刚进入** gated 时报一次：融合状态会跟着每一帧回包重复下发，
            # 逐条打会刷出几十行"告警"，把真正的告警淹掉。
            self.alerts += 1
            basis_list = fused.get("basis") or []
            basis = "+".join(basis_list) or "-"
            # 静止告警与"合成"是两件事：一个是画面不是活的，一个是画面里是假的。
            # 混成"判定为合成"会让人以为模型认出了伪造，其实模型根本没参与。
            if fused.get("live") == "static":
                verdict = fused.get("live_note") or "画面静止，非实时采集"
            else:
                verdict = fused.get("note") or "判定为合成"
            kind = "单模态" if fused.get("single_modal") else "双模态"
            print(f"[ALERT] seq={obj.get('seq')} fused={fused.get('ema')} "
                  f"face={self.last_face_p} audio={audio.get('p_fake')} "
                  f"依据={basis} {kind} → {verdict}")

    async def _report(self, seconds: float) -> None:
        t0 = time.perf_counter()
        while not self.stop.is_set():
            await asyncio.sleep(2.0)
            st = self.link.stats if self.link else LinkStats()
            vs: CaptureStats = self.video.stats if self.video else CaptureStats()
            au: CaptureStats = self.audio.stats if self.audio else CaptureStats()
            face = self.last_face_p
            # 2026-12-09：静音时 dbfs 落到 20*log10(1e-12) = -240.0，打出来像"设备坏了"，
            # 其实是这一秒确实没有任何声音（会议对端静音 / 本机静音）。改成显式的字，
            # 免得现场盯着 -240 去查设备。
            if au.audio_level_dbfs <= -200.0:
                audio_txt = "音频 静音(没收到声音) "
            else:
                audio_txt = f"音频 {au.audio_level_dbfs:6.1f}dBFS "
            print(
                f"[{time.perf_counter() - t0:5.1f}s] "
                f"视频 {vs.video_fps:.1f}fps src={vs.source or '-'} "
                f"{audio_txt}{au.device.split('(')[0][:18] or '-'} "
                f"门控跳过 {au.audio_gated} "
                f"| 上行 {st.bytes_out / 1024:6.1f}KB 发帧 {st.face_sent} 回包 {st.replies} "
                f"rtt {st.rtt_ms:.0f}ms | face_p={face} "
                f"fused={self.fused_level}({self.fused_state})"
            )
            errs = [x for x in (vs.last_error, au.last_error, st.last_error) if x]
            if errs:
                # 别用 ⚠ 这类符号：GBK 控制台编不出会抛 UnicodeEncodeError，
                # 整个采集进程会因此退出（2026-12-09 无窗口采集踩到）。
                print(f"        [!] {errs[0]}")
            if seconds and time.perf_counter() - t0 >= seconds:
                self.stop.set()
                return


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--title", default="", help="窗口标题子串")
    ap.add_argument("--hwnd", type=int, default=0)
    ap.add_argument("--seconds", type=float, default=0, help="运行时长，0=一直跑")
    ap.add_argument("--fps", type=float, default=0)
    ap.add_argument("--max-width", type=int, default=0)
    ap.add_argument(
        "--roi",
        default="",
        help="手动框选人脸区域，归一化 x,y,w,h（0~1），例：0.30,0.10,0.40,0.70",
    )
    ap.add_argument("--headless", action="store_true", help="不启界面（当前唯一模式）")
    args = ap.parse_args()

    cfg = load_client()
    if args.fps:
        cfg.setdefault("capture", {})["fps"] = args.fps
    if args.roi:
        try:
            rect = tuple(float(v) for v in args.roi.replace(" ", "").split(","))
            if len(rect) != 4 or not all(0.0 <= v <= 1.0 for v in rect):
                raise ValueError(rect)
            cfg.setdefault("capture", {})["roi_norm"] = list(rect)
            print(f"       手动框选 roi_norm={rect}")
        except ValueError:
            print(f"       [!] --roi 需要 4 个 0~1 的数，收到 {args.roi!r}，已忽略")
    if args.max_width:
        cfg.setdefault("capture", {})["max_width"] = args.max_width

    hwnd = args.hwnd or None
    if not hwnd:
        hwnd, why = find_hwnd(args.title or str(get(cfg, "capture.window_title", "")))
        print(f"[target] {why}")
        if not hwnd:
            print("提示：先用 python tools/probe_windows.py 看有哪些窗口可选")
            return 2
    print(f"[target] hwnd={hwnd}")

    try:
        return asyncio.run(App(cfg, hwnd).run(seconds=args.seconds))
    except KeyboardInterrupt:
        print("\n[exit] 手动中断")
        return 0
    except Exception as e:  # noqa: BLE001
        # 以前这里会把 traceback 直接抛出去，外部看到的是笼统的"退出码 1"。
        # 统一成可读的 3：0=正常结束 / 2=找不到窗口 / 3=运行期异常。
        import traceback

        traceback.print_exc()
        print(f"\n[exit] 运行期异常：{type(e).__name__}: {e}")
        return 3


if __name__ == "__main__":
    sys.exit(main())
