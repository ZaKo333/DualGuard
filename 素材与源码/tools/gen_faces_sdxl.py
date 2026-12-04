"""用 SDXL-turbo 生成 512 人脸（与 SD-Turbo 那 300 张同一套 prompt、同一命名规律）。

为什么要跨生成器：只测 SD-Turbo 会得到"只认这一个生成器指纹"的假高分。表里必须有一列
pgen_model，说明检测器是在哪个生成器上量的。

流程：native 1024 出图 → 同时存 1024 原图和 512（INTER_AREA 降采样）两版。
512 那版才进可分性表（与 SD-Turbo 的 512 对齐），1024 留着以后查降采样带来的痕迹。

用法：
  python gen_faces_sdxl.py --model _对话与产物/模型/sdxl-turbo --n 100 --tag sdxl
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import pathlib
import time

import cv2
import numpy as np

WS = pathlib.Path(__file__).resolve().parents[2]
GEN = WS / "_对话与产物" / "模型"

PROMPTS = [
    ("p1_cnwoman", "close-up portrait photo of a Chinese woman, 30 years old, natural window light, "
                   "sharp focus, detailed skin texture, 50mm lens"),
    ("p2_elderly", "close-up portrait photo of an elderly man, 75 years old, deep wrinkles, "
                   "soft side light, detailed skin pores, 85mm lens"),
    ("p3_side", "portrait photo of a young woman in three-quarter side view, soft studio light, "
                "neutral background, detailed skin, 85mm lens"),
    ("p4_glasses", "portrait photo of a man wearing glasses, indoor office light, sharp focus, "
                   "detailed eyes and skin, 50mm lens"),
    ("p5_beard", "portrait photo of a bearded man, 40 years old, dramatic window light, "
                 "detailed beard hair, 85mm lens"),
    ("p6_lowlight", "portrait photo of a person at night under a street lamp, low light, "
                    "slight motion blur, high iso noise, 35mm lens"),
]


def write_png(path: pathlib.Path, img_bgr: np.ndarray) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    ok, buf = cv2.imencode(".png", img_bgr)
    if not ok:
        raise RuntimeError(f"编码失败 {path}")
    buf.tofile(str(path))                     # 中文路径安全
    return hashlib.sha256(buf.tobytes()).hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default=str(GEN / "sdxl-turbo"))
    ap.add_argument("--n", type=int, default=100)
    ap.add_argument("--tag", default="sdxl")
    ap.add_argument("--native", type=int, default=1024)
    ap.add_argument("--out", type=int, default=512)
    ap.add_argument("--steps", type=int, default=2)
    ap.add_argument("--per-prompt", type=int, default=0, help="每组的张数（0=自动均分）")
    ap.add_argument("--offload", action="store_true",
                    help="强制 model cpu offload（8 GB 显存上全量驻留会溢出到共享内存，慢 30 倍）")
    a = ap.parse_args()

    import torch
    from diffusers import AutoPipelineForText2Image

    t0 = time.time()
    pipe = AutoPipelineForText2Image.from_pretrained(
        a.model, torch_dtype=torch.float16, variant="fp16", use_safetensors=True)
    pipe.set_progress_bar_config(disable=True)
    if a.offload:
        pipe.enable_model_cpu_offload()
        where = "cpu-offload"
    else:
        try:
            pipe.to("cuda")
            where = "cuda"
        except Exception as e:                 # noqa: BLE001  显存不够就退 CPU offload
            print(f"  [warn] 直接上显存失败（{str(e)[:80]}），改用 model cpu offload")
            pipe.enable_model_cpu_offload()
            where = "cpu-offload"
    for fn in ("enable_vae_slicing", "enable_vae_tiling"):
        try:
            getattr(pipe.vae, fn.replace("enable_vae_", "enable_"))()
        except Exception:                      # noqa: BLE001  diffusers 版本差异，能跑就行
            pass
    try:                                       # 8 GB 显存上 channels_last + cudnn 基准能省一截
        pipe.unet.to(memory_format=torch.channels_last)
        torch.backends.cudnn.benchmark = True
    except Exception:                          # noqa: BLE001
        pass
    print(f"pipeline ready on {where}  {time.time()-t0:.0f}s", flush=True)

    per = a.per_prompt or max(1, a.n // len(PROMPTS))
    root = GEN / f"gen_{a.tag}"
    rows = []
    done = 0
    for pid, prompt in PROMPTS:
        for seed in range(1, per + 1):
            if done >= a.n:
                break
            name = f"x{seed:03d}_{pid}.png"
            small_p = root / str(a.out) / name
            if small_p.exists():               # 断点续跑：已有就跳过出图，只补 manifest
                rows.append({"file": name, "seed": seed, "prompt_id": pid, "prompt": prompt,
                             "steps": a.steps, "guidance": 0.0, "native": a.native,
                             "saved": a.out, "pipeline": a.tag,
                             "sha256": hashlib.sha256(small_p.read_bytes()).hexdigest()})
                done += 1
                print(f"  [{done:3d}/{a.n}] {name}  已在", flush=True)
                continue
            g = torch.Generator(device="cuda" if where == "cuda" else "cpu").manual_seed(seed)
            t1 = time.time()
            img = pipe(prompt=prompt, num_inference_steps=a.steps, guidance_scale=0.0,
                       width=a.native, height=a.native, generator=g).images[0]
            arr = np.array(img)[:, :, ::-1].copy()          # RGB -> BGR
            if not np.isfinite(arr).all() or arr.std() < 1.0:
                print(f"  [!] {pid} seed {seed} 出图异常（NaN/纯色），跳过")
                continue
            h = write_png(root / str(a.native) / name, arr)
            small = cv2.resize(arr, (a.out, a.out), interpolation=cv2.INTER_AREA)
            write_png(small_p, small)
            rows.append({"file": name, "seed": seed, "prompt_id": pid, "prompt": prompt,
                         "steps": a.steps, "guidance": 0.0, "native": a.native,
                         "saved": a.out, "pipeline": a.tag, "sha256": h})
            done += 1
            print(f"  [{done:3d}/{a.n}] {name}  {time.time()-t1:.1f}s", flush=True)
        if done >= a.n:
            break

    man = root / f"gen_{a.tag}_manifest.csv"
    with open(man, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    (root / f"gen_{a.tag}_summary.json").write_text(
        json.dumps({"n": done, "pipeline": a.tag, "model": a.model, "native": a.native,
                    "saved": a.out, "steps": a.steps, "elapsed_s": round(time.time() - t0, 1),
                    "where": where}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[完成] {done} 张 → {root}  {time.time()-t0:.0f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
