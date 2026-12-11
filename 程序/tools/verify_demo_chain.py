"""T2：演示素材链路验证（真机，不是离线）。

做法：把 picked=yes 的素材逐张显示成静帧靶子窗 → 起真客户端 → 让服务端
走完整链路（WGC 抓帧 → FaceDet → 补丁 → 判定头 → 分档阈值）→ 从
`out\\svc_ours.log` 抓服务端自己打的 `[generated]` 行，和离线分数对账。

为什么只抽 3 条：其余 9 条与这 3 条共用同一条代码路径，抽样的目的是
证明"离线 → 真机"这条链没断，不是重复跑 12 遍。
"""

from __future__ import annotations

import os
import sys
import re
import subprocess
import time
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable          # 12-11：不再写死开发机 conda 路径
EXE = ROOT / "dist" / "ShenYingGuard" / "ShenYingGuard.exe"
LOG = ROOT / "out" / "svc_ours.log"
MODELS = ROOT.parent / "模型资源"

CASES = [
    ("g233", MODELS / "gen300" / "g233_p5_beard.png", "+14.70", "4.40", "suspected"),
    ("g048", MODELS / "gen300" / "g048_p1_cnwoman.png", "+9.85", "0.00", "suspected"),
    ("r017", MODELS / "real300" / "512" / "r017_01.png", "-5.66", "0.00", "clear"),
]

GEN_RE = re.compile(
    r"\[generated\] seq=\d+ score=(-?\d+\.\d+) state=(\w+) patch_px=(\d+) "
    r"lap_var=(-?\d+\.?\d*) ms=(\d+) mode=(\w+) thr=(\d+\.\d+)"
)


def kill_clients() -> None:
    subprocess.run(["taskkill", "/F", "/IM", "ShenYingGuard.exe"],
                   capture_output=True, text=True, errors="replace")
    # 静帧靶子窗（show_image 的 python 进程）
    out = subprocess.run(["powershell", "-NoProfile", "-Command",
                          "Get-Process python -ErrorAction SilentlyContinue | "
                          "Where-Object { $_.MainWindowTitle -like '*SY-T2*' } | "
                          "ForEach-Object { $_.Id }"],
                         capture_output=True, text=True, errors="replace")
    for pid in out.stdout.split():
        if pid.strip().isdigit():
            subprocess.run(["taskkill", "/F", "/T", "/PID", pid.strip()],
                           capture_output=True, text=True, errors="replace")


def log_size() -> int:
    return LOG.stat().st_size if LOG.exists() else 0


def tail_from(offset: int) -> str:
    if not LOG.exists():
        return ""
    with LOG.open("rb") as f:
        f.seek(offset)
        return f.read().decode("utf-8", errors="replace")


def run_case(name: str, img: Path) -> dict:
    tag = f"SY-T2-{name}"
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    # 必须 1:1 显示：窗口小于原图时人脸像素会跟着缩，判定头分数就不是离线那套了
    # （第一版没传 --windowed，512 的图被显示成 ~300，补丁 277→160、+14.70→+4.79）。
    try:
        import cv2

        im = cv2.imdecode(np.fromfile(str(img), dtype=np.uint8), cv2.IMREAD_COLOR)
        win = int(min(720, im.shape[1]))
    except Exception:
        win = 512
    show = subprocess.Popen(
        [PY, str(ROOT / "tools" / "show_image.py"), "--image", str(img),
         "--title", tag, "--seconds", "70", "--windowed", str(win)],
        cwd=str(ROOT), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    time.sleep(4)
    off = log_size()
    subprocess.Popen([str(EXE), "--title", tag, "--i-consent", "--autostart"],
                     cwd=str(ROOT), env=env)
    time.sleep(55)
    block = tail_from(off)
    rows = GEN_RE.findall(block)
    kill_clients()
    try:
        show.terminate()
    except Exception:
        pass
    time.sleep(2)
    return {"rows": rows, "raw": block}


def main() -> int:
    if not EXE.exists():
        print("[SKIP] 本脚本驱动的是已退役的 PySide6 客户端，产品包里没有它。")
        print("       现在的采集链路请用 smoke_local.py（走 :8770）。")
        return 2
    print("T2 演示素材链路验证（真机）")
    print("=" * 78)
    results = []
    for name, img, exp_score, exp_thr, exp_state in CASES:
        if not img.exists():
            print(f"[SKIP] 素材不在本机：{img}")
            return 1
        kill_clients()
        time.sleep(2)
        print(f"\n--- {name}: {img.name}（离线 {exp_score} / thr {exp_thr} / {exp_state}）---")
        r = run_case(name, img)
        if not r["rows"]:
            print("  [XX] 服务端没有打出 [generated] 行")
            print("  末尾日志：" + "\n".join(r["raw"].splitlines()[-6:]))
            results.append((name, None, None, None, exp_score, exp_thr, False))
            continue
        last = r["rows"][-1]
        score, state, patch, lap, ms, mode, thr = last
        # 判据只看三件事：结论一致、分数同侧且偏离 ≤3 分、闸门没把它挡掉。
        # **不比 thr**：真机补丁会被 `client.yaml: max_width 384` 重新夹一遍，
        # 尺寸变了档位自然会切（g233 离线 277px→+4.40，真机 384px→+0.00），
        # 这是分档机制的预期行为，不是链路坏了。
        ok = (state == exp_state and abs(float(score) - float(exp_score)) <= 3.0)
        note = "" if abs(float(thr) - float(exp_thr)) < 0.01 else f"（档位由 {exp_thr} 切到 {thr}）"
        print(f"  真机 score={score} state={state} patch={patch}px lap={lap} "
              f"thr={thr} ms={ms}（{len(r['rows'])} 帧有结论）{note}")
        results.append((name, score, thr, state, exp_score, exp_thr, ok))

    print("\n" + "=" * 78)
    passed = sum(1 for x in results if x[-1])
    for name, score, thr, state, exp_score, exp_thr, ok in results:
        mark = "OK" if ok else "XX"
        print(f"  {mark}  {name:6s} 离线 {exp_score:>7s}/thr {exp_thr:>4s} → "
              f"真机 {str(score):>7s}/thr {str(thr):>4s} state={state}")
    print(f"\n链路一致：{passed}/{len(results)}")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
