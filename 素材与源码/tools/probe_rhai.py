"""对隔壁交付的 rh-ai-detector 做"我们自己数据"的验收。

对方 91 项回归测的是接口契约，这里测的是**我们关心的问题**：
  1. 真人画面在他们模型上会不会被判 AI（误报）；
  2. 美颜/降噪/我们自己的 384宽 q75 管线，会把 p_fake 推到什么程度
     —— 这正是《02-模型训练思路-交接-美颜降噪场景》里担心的"双向伤害"；
  3. 语音：真人 vs TTS（用他们自带的 DECRO 中文样本），以及我们采集到的静音段。

用法：
    set SHENYING_RECHECK_KEY=<你的 X-API-Key>
    python tools\\probe_rhai.py --url http://127.0.0.1:10091
    python tools\\probe_rhai.py --visual-only / --voice-only
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import cv2

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from shared.imgio import imread, imwrite  # noqa: E402

# 上游套件的测试样本目录：默认取同工作区的 `鉴真模型/`，可用环境变量覆盖
SUITE_ROOT = Path(os.environ.get("SHENYING_SUITE_ROOT", ROOT.parent / "鉴真模型"))
FIXTURES = (SUITE_ROOT / "RealHuman-Detection-Suite-v2.0" / "RealHuman-Detection-Suite"
            / "rh-ai-detector" / "tests" / "fixtures")


def post(url: str, key: str, payload: dict, timeout: float = 120.0) -> dict:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Content-Type": "application/json", "X-API-Key": key})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        return {"code": e.code, "msg": f"HTTP {e.code}: {body[:200]}", "data": None}


def b64_jpeg(bgr, quality: int = 95) -> str:
    ok, buf = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    if not ok:
        raise RuntimeError("JPEG 编码失败")
    return base64.b64encode(buf.tobytes()).decode("ascii")


def b64_file(p: Path) -> str:
    return base64.b64encode(p.read_bytes()).decode("ascii")


# ---------------- 退化变体（与 calibrate_degradation.py 同口径） ----------------
def variant_beauty(img, c_pct: float):
    radius = max(3, int(round(img.shape[0] * c_pct / 100.0)))
    radius = radius if radius % 2 == 1 else radius + 1
    return cv2.bilateralFilter(img, radius, 40, 40)


def variant_sharpen(img):
    blur = cv2.GaussianBlur(img, (0, 0), 1.2)
    return cv2.addWeighted(img, 1.6, blur, -0.6, 0)


def variant_pipeline(img, max_width: int = 384, quality: int = 75):
    h, w = img.shape[:2]
    if w > max_width:
        img = cv2.resize(img, (max_width, int(round(h * max_width / w))), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    return cv2.imdecode(buf, cv2.IMREAD_COLOR)


def variant_denoise(img):
    return cv2.GaussianBlur(img, (5, 5), 1.8)


def build_variants(base):
    """返回 [(名字, 图像, 退化档位说明)]。"""
    out = [("F0 原始", base, "清晰")]
    b3 = variant_beauty(base, 3.0)
    out.append(("F2 磨皮 c=3%", b3, "轻微平滑"))
    out.append(("F2b 磨皮+锐化回补", variant_sharpen(b3), "清晰（盲区）"))
    out.append(("F3 我们的管线 384/q75", variant_pipeline(base), "清晰"))
    out.append(("F3b 磨皮 c=3% + 管线", variant_pipeline(b3), "轻微平滑"))
    out.append(("F4 重高斯降噪", variant_denoise(base), "明显磨皮/降噪"))
    return out


def frames_for(img, n: int = 8, jitter: bool = True) -> list[str]:
    """把同一张脸做成 n 帧（轻微位移+增益抖动），模拟视频连续性。

    对方自然信号需要 ≥8 帧有效人脸帧；纯复制同一张帧会被判"冻结"，
    这里给 1~2 像素的抖动和 ±2% 亮度变化，避免用静态图得到假的"不自然"结论。
    """
    import numpy as np

    rng = np.random.default_rng(0)
    out = []
    for i in range(n):
        dx, dy = int(rng.integers(-2, 3)), int(rng.integers(-2, 3))
        m = np.float32([[1, 0, dx], [0, 1, dy]])
        j = cv2.warpAffine(img, m, (img.shape[1], img.shape[0]), borderMode=cv2.BORDER_REPLICATE)
        gain = 1.0 + float(rng.uniform(-0.02, 0.02))
        j = np.clip(j.astype(np.float32) * gain, 0, 255).astype(np.uint8)
        out.append(b64_jpeg(j, 95))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:10091")
    ap.add_argument("--key", default=os.environ.get("SHENYING_RECHECK_KEY", ""),
                    help="X-API-Key；默认读环境变量 SHENYING_RECHECK_KEY")
    ap.add_argument("--image", default=str(ROOT / "out" / "face_ref.png"))
    ap.add_argument("--visual-only", action="store_true")
    ap.add_argument("--voice-only", action="store_true")
    ap.add_argument("--audio", default=str(ROOT / "out" / "probe_selftest_loopback.wav"))
    args = ap.parse_args()

    fails: list[str] = []
    results: list[dict] = []

    if not args.voice_only:
        base = imread(args.image)
        if base is None:
            print(f"[FAIL] 读不到图像：{args.image}")
            return 2
        # 人脸占画面比例太小时对方会判"无人脸"，先把素材裁成正方形人脸照
        h, w = base.shape[:2]
        side = min(h, w)
        base = base[(h - side) // 2:(h - side) // 2 + side, (w - side) // 2:(w - side) // 2 + side]
        print(f"视觉素材：{args.image} → 裁成 {side}x{side}，变体如下\n")
        print(f"{'变体':26s} {'自然分':>7s} {'轻量P(fake)':>12s} {'级联结论':>8s} {'置信度':>7s} {'帧数':>5s} {'耗时ms':>7s}")
        for name, img, expect in build_variants(base):
            frames = frames_for(img)
            r = post(f"{args.url}/api/v1/detect/cascade", args.key, {"frames": frames})
            if r.get("code") != 0:
                print(f"{name:26s}  调用失败：{r.get('msg')}")
                fails.append(f"{name}: {r.get('msg')}")
                continue
            d = r["data"]
            st = d.get("stages", {})
            nat = (st.get("natural") or {}).get("natural_score")
            light = (st.get("light") or {})
            pf = light.get("p_fake")
            verdict = d.get("final_verdict")
            results.append({"variant": name, "expect": expect, "p_fake": pf,
                            "verdict": verdict, "confidence": d.get("confidence"),
                            "natural": nat, "elapsed_ms": d.get("total_elapsed_ms")})
            print(f"{name:26s} {('-' if nat is None else f'{nat:.3f}'):>7s} "
                  f"{('-' if pf is None else f'{pf:.3f}'):>12s} {str(verdict):>8s} "
                  f"{d.get('confidence', 0):>7.3f} {len(frames):>5d} {d.get('total_elapsed_ms', 0):>7.0f}")
            if verdict == "ai":
                fails.append(f"{name} 被判 AI（p_fake={pf}）")

    if not args.visual_only:
        print("\n语音：")
        print(f"{'样本':30s} {'结论':>10s} {'置信度':>8s} {'可用窗口':>8s} {'耗时ms':>7s}")
        voice_cases = [("真人 speech_real.flac（DECRO 中文）", FIXTURES / "speech_real.flac", "human"),
                       ("TTS speech_fake.flac（DECRO 中文）", FIXTURES / "speech_fake.flac", "ai")]
        if Path(args.audio).exists():
            voice_cases.append(("我们采到的回环静音段", Path(args.audio), "uncertain"))
        for label, p, expect in voice_cases:
            if not p.exists():
                print(f"{label:30s}  跳过（文件不存在）")
                continue
            r = post(f"{args.url}/api/v1/detect/voice", args.key, {"audio": b64_file(p)})
            if r.get("code") != 0:
                print(f"{label:30s}  调用失败：{r.get('msg')}")
                fails.append(f"{label}: {r.get('msg')}")
                continue
            d = r["data"]
            audio = d.get("audio") or {}
            print(f"{label:30s} {str(d.get('final_verdict')):>10s} {d.get('confidence', 0):>8.3f} "
                  f"{audio.get('usable_windows', '-'):>8} {d.get('total_elapsed_ms', 0):>7.0f}")
            if expect and d.get("final_verdict") != expect:
                fails.append(f"{label} 期望 {expect}，实际 {d.get('final_verdict')}")

    out = ROOT / "out" / "rhai_probe.json"
    out.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n明细已存：{out}")
    if fails:
        print(f"\n== {len(fails)} 项有问题 ==")
        for f in fails:
            print("  - " + f)
        return 1
    print("\n== 全部符合预期 ==")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
