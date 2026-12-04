# -*- coding: utf-8 -*-
"""从 hf-mirror 并发分块下载 SD-Turbo（fp16），落到本地目录。

为什么不用 from_pretrained 直接下：hf_hub 单连接走 Xet 桥只有 ~0.8 MB/s，
2.6 GB 要近一小时。curl 多进程分段能到 6–8 MB/s，十分钟内完事。

为什么用 curl 而不是 urllib：urllib 在 302 跳到 CAS 后的分段请求会挂住，
curl -L 稳定。每个分段一个独立 part 文件，全部到位后再拼接。

断点续传：目标文件已存在且大小一致就跳过。

用法：
  python -u fetch_sd_turbo.py             # 下到 _对话与产物\\模型\\sd-turbo
  python -u fetch_sd_turbo.py --workers 8
"""
from __future__ import annotations

import argparse
import math
import os
import pathlib
import subprocess
import sys
import time

WS = pathlib.Path(__file__).resolve().parents[2]
DST = WS / "_对话与产物" / "模型" / "sd-turbo"
BASE = "https://hf-mirror.com/stabilityai/sd-turbo/resolve/main/"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"

FILES = [
    ("model_index.json", 616),
    ("scheduler/scheduler_config.json", 553),
    ("text_encoder/config.json", 618),
    ("text_encoder/model.fp16.safetensors", 680820392),
    ("tokenizer/merges.txt", 524619),
    ("tokenizer/special_tokens_map.json", 574),
    ("tokenizer/tokenizer_config.json", 855),
    ("tokenizer/vocab.json", 1059962),
    ("unet/config.json", 1867),
    ("unet/diffusion_pytorch_model.fp16.safetensors", 1731904736),
    ("vae/config.json", 655),
    ("vae/diffusion_pytorch_model.fp16.safetensors", 167335342),
]


def curl(url: str, out: pathlib.Path, start: int | None = None, end: int | None = None) -> int:
    cmd = ["curl.exe", "-sL", "--fail", "-A", UA, "--retry", "3", "--retry-delay", "2",
           "-o", str(out)]
    if start is not None:
        cmd += ["-r", f"{start}-{end}"]
    cmd.append(url)
    return subprocess.call(cmd)


def download(rel: str, size: int, workers: int) -> None:
    dst = DST / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists() and dst.stat().st_size == size:
        print(f"跳过 {rel}")
        return
    url = BASE + rel
    if size < 4 << 20:
        part = dst.with_suffix(dst.suffix + ".part")
        curl(url, part)
        if part.stat().st_size != size:
            raise SystemExit(f"{rel} 大小不符：{part.stat().st_size} != {size}")
        os.replace(part, dst)
        print(f"完成 {rel}  {size / 1024:.0f} KB")
        return

    parts = min(workers, max(1, math.ceil(size / (4 << 20))))
    step = math.ceil(size / parts)
    chunks = [(i, i * step, min(size - 1, (i + 1) * step - 1)) for i in range(parts)]
    files = [dst.with_suffix(dst.suffix + f".p{i}") for i, _, _ in chunks]
    for i, s, e in chunks:
        if files[i].exists() and files[i].stat().st_size == e - s + 1:
            continue
        if files[i].exists():
            files[i].unlink()

    procs = []
    for i, s, e in chunks:
        if files[i].exists():
            continue
        procs.append((i, subprocess.Popen(
            ["curl.exe", "-sL", "--fail", "-A", UA, "--retry", "3", "--retry-delay", "2",
             "-o", str(files[i]), "-r", f"{s}-{e}", url])))

    t0 = time.time()
    while any(p.poll() is None for _, p in procs):
        done = sum(f.stat().st_size for f in files if f.exists())
        print(f"\r  {rel}  {done / 1e6:7.1f}/{size / 1e6:.1f} MB  "
              f"{done / max(0.1, time.time() - t0) / 1e6:5.2f} MB/s", end="", flush=True)
        time.sleep(2)
    print()

    for i, s, e in chunks:
        if files[i].stat().st_size != e - s + 1:
            raise SystemExit(f"{rel} 分段 {i} 不完整：{files[i].stat().st_size} != {e - s + 1}")
    tmp = dst.with_suffix(dst.suffix + ".part")
    with open(tmp, "wb") as out:
        for f in files:
            with open(f, "rb") as src:
                while True:
                    buf = src.read(8 << 20)
                    if not buf:
                        break
                    out.write(buf)
    for f in files:
        f.unlink()
    if tmp.stat().st_size != size:
        raise SystemExit(f"{rel} 拼接后大小不符：{tmp.stat().st_size} != {size}")
    os.replace(tmp, dst)
    print(f"完成 {rel}  {size / 1e6:.0f} MB")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()
    DST.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    for rel, size in FILES:
        download(rel, size, args.workers)
    total = sum(f.stat().st_size for f in DST.rglob("*") if f.is_file())
    print(f"\n完成：{total / 1e9:.2f} GB → {DST}  用时 {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
