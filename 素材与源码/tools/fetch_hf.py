"""从 hf-mirror 拉 diffusers 仓库的指定文件（curl 多进程分块，带断点续传与长度校验）。

为什么不用 from_pretrained 直连：单连接走 Xet CAS 只有 ~0.8 MB/s，2.6 GB 要近一小时；
10 路分块 curl 实测 9 MB/s。小文件（<4 MB）用 Range 会被 CDN 403，必须整取。

用法：
  python fetch_hf.py --repo stabilityai/sdxl-turbo --dest _对话与产物/模型/sdxl-turbo \
      --files model_index.json scheduler/scheduler_config.json unet/config.json ...
"""
from __future__ import annotations

import argparse
import math
import os
import pathlib
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

WS = pathlib.Path(__file__).resolve().parents[2]
KIND = "models"                                   # --dataset 时变 datasets
BASE = "https://hf-mirror.com/{kind}/{repo}/resolve/main/{rel}"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"
CHUNK = 8 * 1024 * 1024
WORKERS = 10


def curl(url: str, out: pathlib.Path | None = None, rng: tuple[int, int] | None = None,
         head: bool = False) -> bytes:
    cmd = ["curl.exe", "-sL", "--fail", "-A", UA, "--http1.1",
           "--retry", "5", "--retry-all-errors", "--retry-delay", "2",
           "--connect-timeout", "20", "--max-time", "900"]
    if head:
        cmd += ["-I"]
    if rng:
        cmd += ["-r", f"{rng[0]}-{rng[1]}"]
    if out is not None:
        cmd += ["-o", str(out)]
    cmd.append(url)
    r = subprocess.run(cmd, capture_output=True)
    if r.returncode != 0:
        raise RuntimeError(f"curl 失败 {r.returncode}: {r.stderr.decode(errors='replace')[:200]}")
    return r.stdout


def remote_size(url: str) -> int:
    txt = curl(url, head=True).decode(errors="replace")
    for line in txt.splitlines():
        if line.lower().startswith("content-length:"):
            return int(line.split(":", 1)[1].strip())
    return -1


def api_sizes(repo: str) -> dict[str, int]:
    """从 hf-mirror 的 tree API 拿真实字节数。HEAD 的 content-length 对 LFS 文件不可靠
    （model_index.json 报 258、实际 685），分块下载必须先拿到准确长度。"""
    import json

    url = f"https://hf-mirror.com/api/{KIND}/{repo}/tree/main?recursive=true"
    try:
        data = json.loads(curl(url).decode("utf-8"))
    except Exception as e:                                   # noqa: BLE001
        print(f"  [!] tree API 失败（{e}），退回 HEAD")
        return {}
    out = {}
    for e in data:
        if e.get("type") != "file":
            continue
        out[e["path"]] = int((e.get("lfs") or {}).get("size") or e.get("size") or -1)
    return out


def fetch_one(url: str, dst: pathlib.Path, size: int) -> None:
    if dst.exists() and dst.stat().st_size == size:
        print(f"  [=] {dst.name} 已在")
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    if size < 4 * 1024 * 1024:
        curl(url, out=dst)
    else:
        parts = math.ceil(size / CHUNK)
        tmp = [dst.with_suffix(dst.suffix + f".p{i}") for i in range(parts)]
        for rnd in range(1, 5):
            jobs = []
            for i in range(parts):
                s = i * CHUNK
                e = min(size - 1, s + CHUNK - 1)
                if tmp[i].exists() and tmp[i].stat().st_size == e - s + 1:
                    continue
                jobs.append((i, s, e))
            if not jobs:
                break
            print(f"  [.] {dst.name} 还需 {len(jobs)} 块（第 {rnd} 轮）", flush=True)
            bad = 0
            with ThreadPoolExecutor(max_workers=WORKERS) as ex:
                futs = [(i, ex.submit(curl, url, tmp[i], (s, e))) for i, s, e in jobs]
                for i, f in futs:
                    try:
                        f.result()
                    except Exception as e:                      # noqa: BLE001
                        bad += 1
                        print(f"    [!] 块 {i} 失败：{str(e)[:90]}", flush=True)
            if bad == 0:
                break
            time.sleep(3)
        with open(dst, "wb") as out:
            for t in tmp:
                out.write(t.read_bytes())
                t.unlink()
    got = dst.stat().st_size
    if got != size:
        raise RuntimeError(f"{dst.name} 长度不对 {got} != {size}")
    print(f"  [OK] {dst.name}  {size/2**20:.1f} MB")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--dest", required=True)
    ap.add_argument("--files", nargs="+", required=True)
    ap.add_argument("--dataset", action="store_true", help="从 datasets 而非 models 拉")
    a = ap.parse_args()

    global KIND
    KIND = "datasets" if a.dataset else "models"
    dest = (WS / a.dest) if not pathlib.Path(a.dest).is_absolute() else pathlib.Path(a.dest)
    t0 = time.time()
    sizes = api_sizes(a.repo)
    total = 0
    for rel in a.files:
        url = BASE.format(kind=KIND, repo=a.repo, rel=rel)
        size = sizes.get(rel, -1)
        if size < 0:
            size = remote_size(url)
        if size < 0:
            print(f"  [!] 拿不到长度，跳过 {rel}")
            continue
        total += size
        fetch_one(url, dest / rel, size)
    print(f"[完成] {total/2**30:.2f} GB / {time.time()-t0:.0f}s -> {dest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
