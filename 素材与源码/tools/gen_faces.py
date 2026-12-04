# -*- coding: utf-8 -*-
"""用 SD-Turbo 生成 300 张 512×512 人脸，供"识别 AI 生成人脸"可分性验收。

为什么是这批 prompt：交接文档要求覆盖正脸/侧脸/年龄/性别/戴镜/胡须/低光模糊。
最后一组（低光+微糊）是**难负样本**——越糊越接近真人视频帧的频谱，
如果它照样能被判出来，说明 GenD 不是在数清晰度。

不做任何人脸修复（GFPGAN/CodeFormer），线上链路没有增强。

用法：
  python gen_faces.py               # 全量 300 张，已存在的跳过
  python gen_faces.py --limit 10    # 先出 10 张看质量与耗时
  python gen_faces.py --steps 2 --batch 4
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import pathlib
import sys
import time

import torch

WS = pathlib.Path(__file__).resolve().parents[2]
OUT = WS / "_对话与产物" / "模型" / "gen300"
LOCAL = WS / "_对话与产物" / "模型" / "sd-turbo"
MODEL_ID = "stabilityai/sd-turbo"

# (prompt_id, prompt, 每组的张数由 --per-group 决定)
PROMPTS = [
    ("p1_cnwoman", "portrait of a Chinese woman, natural window light, sharp focus, 50mm"),
    ("p2_elderly", "portrait of an elderly man with wrinkled skin, soft daylight, close-up"),
    ("p3_side", "side profile portrait of a woman looking left, plain grey background"),
    ("p4_glasses", "young woman smiling, wearing glasses, indoor daylight, head and shoulders"),
    ("p5_beard", "man with a full beard, studio lighting, dark background, sharp detail"),
    ("p6_lowlight", "portrait of a person in dim low light, slight motion blur, noisy grain"),
]

STEPS = 2
GUIDANCE = 0.0
SIZE = 512


def sha256(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_pipe():
    from diffusers import AutoPipelineForText2Image

    src = str(LOCAL) if (LOCAL / "model_index.json").exists() else MODEL_ID
    print(f"模型来源 {src}")
    pipe = AutoPipelineForText2Image.from_pretrained(
        src, torch_dtype=torch.float16, variant="fp16"
    )
    pipe.to("cuda")
    pipe.set_progress_bar_config(disable=True)
    pipe.enable_attention_slicing()
    return pipe


def gen_batch(pipe, prompt: str, seeds: list[int], steps: int):
    gens = [torch.Generator(device="cuda").manual_seed(s) for s in seeds]
    out = pipe(
        prompt=[prompt] * len(seeds),
        num_inference_steps=steps,
        guidance_scale=GUIDANCE,
        width=SIZE,
        height=SIZE,
        generator=gens,
    ).images
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--per-group", type=int, default=50)
    ap.add_argument("--steps", type=int, default=STEPS)
    ap.add_argument("--batch", type=int, default=4)
    ap.add_argument("--limit", type=int, default=0, help="只生成前 N 张，用于试跑")
    args = ap.parse_args()

    if not torch.cuda.is_available():
        print("CUDA 不可用，SD-Turbo fp16 会非常慢，先检查驱动/环境")
        return 2

    OUT.mkdir(parents=True, exist_ok=True)
    jobs = []
    seed = 0
    for pid, prompt in PROMPTS:
        for _ in range(args.per_group):
            seed += 1
            jobs.append((seed, pid, prompt))
    if args.limit:
        jobs = jobs[: args.limit]

    todo = [j for j in jobs if not (OUT / f"g{j[0]:03d}_{j[1]}.png").exists()]
    print(f"共 {len(jobs)} 张，待生成 {len(todo)} 张，模型 {MODEL_ID}，steps={args.steps}")
    if not todo:
        print("已全部存在，仅重建 manifest")
        todo = []

    pipe = load_pipe() if todo else None
    t0 = time.time()
    done = 0
    batch = max(1, args.batch)
    i = 0
    while i < len(todo):
        chunk = todo[i : i + batch]
        seeds = [c[0] for c in chunk]
        pid, prompt = chunk[0][1], chunk[0][2]
        # 同一批只能是一个 prompt，跨组边界时截断
        if any(c[1] != pid for c in chunk):
            chunk = chunk[: next(k for k, c in enumerate(chunk) if c[1] != pid)]
            seeds = [c[0] for c in chunk]
        try:
            images = gen_batch(pipe, prompt, seeds, args.steps)
        except RuntimeError as exc:                                  # noqa: BLE001
            if "out of memory" not in str(exc).lower() or batch == 1:
                raise
            torch.cuda.empty_cache()
            batch = max(1, batch // 2)
            print(f"OOM → batch 降到 {batch}")
            continue
        for (s, p_id, _), img in zip(chunk, images):
            img.save(OUT / f"g{s:03d}_{p_id}.png")
            done += 1
        i += len(chunk)
        el = time.time() - t0
        if done % 20 == 0 or i >= len(todo):
            print(f"{done}/{len(todo)}  {el:.0f}s  {el / max(1, done):.2f}s/张", flush=True)

    rows = []
    for s, pid, prompt in jobs:
        p = OUT / f"g{s:03d}_{pid}.png"
        if not p.exists():
            continue
        rows.append({
            "file": p.name, "seed": s, "prompt_id": pid, "prompt": prompt,
            "steps": args.steps, "guidance": GUIDANCE,
            "width": SIZE, "height": SIZE, "sha256": sha256(p),
        })
    man = OUT / "gen_manifest.csv"
    with open(man, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()) if rows else
                           ["file", "seed", "prompt_id", "prompt", "steps", "guidance",
                            "width", "height", "sha256"])
        w.writeheader()
        w.writerows(rows)
    print(f"\n落盘 {len(rows)} 张 → {OUT}\nmanifest → {man}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
