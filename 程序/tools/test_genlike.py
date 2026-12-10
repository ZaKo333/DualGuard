"""genlike（整脸生成频域轴）的契约测试。

它只做提示、不进融合，所以测试也只保证：
  - 三个量都在、都合理时才敢给结论
  - 缺量 / 清晰度不足时给 unknown，绝不默认 normal 或 gen_like
  - 阈值来自基线 json，且读文件要容得下 BOM（2026-12-03 踩过）
  - 关掉开关就是 disabled

跑法：python tools/test_genlike.py
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.core import genlike  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"[ok  ] {name}", detail)
    else:
        FAIL += 1
        print(f"[FAIL] {name}", detail)


def base_ev(chan=0.22, p1=0.10, lap=800.0) -> dict:
    """默认值取真人中位附近（chan_hf 实测中位 0.224）——不能拿 0.5，那已经超过 p95 了。"""
    return {"chan_hf": chan, "P1_hf_lf": p1, "lap_var": lap}


def main() -> int:
    cfg = genlike.config_from_baseline()
    check("基线读到了（n_frames 不是 None）", "n=" in cfg.note and "None" not in cfg.note, cfg.note)
    check("阈值与基线一致", abs(cfg.chan_hf_p95 - 0.4021) < 1e-6 and abs(cfg.lap_var_min - 218.2) < 1.0,
          f"chan_hf_p95={cfg.chan_hf_p95} lap_var_min={cfg.lap_var_min}")

    # 1) 色度高频超 p95 → gen_like
    r = genlike.evaluate(base_ev(chan=0.60), cfg)
    check("色度高频超阈值判疑似生成", r["state"] == "gen_like", str(r))

    # 2) P1 低于 p05 → flat_like（翻拍/强降噪）
    r = genlike.evaluate(base_ev(chan=0.20, p1=-1.20), cfg)
    check("高频被抹平判 flat_like", r["state"] == "flat_like", str(r))

    # 3) 正常区间 → normal
    r = genlike.evaluate(base_ev(), cfg)
    check("正常区间不报警", r["state"] == "normal", str(r))

    # 4) 清晰度不足（lap_var 低于 p05）→ unknown，不猜
    r = genlike.evaluate(base_ev(chan=0.60, lap=100.0), cfg)
    check("清晰度不足时不下结论", r["state"] == "unknown", str(r))

    # 5) 缺量 → unknown
    r = genlike.evaluate({"chan_hf": 0.6}, cfg)
    check("缺量时不下结论", r["state"] == "unknown", str(r))

    # 6) 关闭开关
    off = genlike.GenLikeConfig(enabled=False)
    r = genlike.evaluate(base_ev(chan=0.9), off)
    check("开关关闭时 disabled", r["state"] == "disabled", str(r))

    # 7) 带 BOM 的基线也要读得动（PowerShell 写文件会带 BOM）
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "b.json"
        p.write_text(json.dumps({"n_frames": 7, "features": {
            "chan_hf": {"p95": 0.71}, "P1_hf_lf": {"p05": -2.0}, "lap_var": {"p05": 111.0}}}),
            encoding="utf-8-sig")
        b = genlike.load_baseline(p)
        check("带 BOM 的基线能读", b.get("n_frames") == 7, str(b.get("n_frames")))
        c2 = genlike.config_from_baseline(b)
        check("阈值从基线取（不是写死）", abs(c2.chan_hf_p95 - 0.71) < 1e-9 and abs(c2.lap_var_min - 111.0) < 1e-9,
              f"{c2.chan_hf_p95}/{c2.lap_var_min}")

    print(f"\n{PASS} PASS / {FAIL} FAIL")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
