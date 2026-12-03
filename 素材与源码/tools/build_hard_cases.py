"""把「真人被判高分」的样本单独拉一份清单（真人难例集）。

为什么要有这个集子：真人分布不是一个人，是一群相机、一群光照、一群编码。
主表的均值/AUC 会把尾巴藏起来：换脸 AUC 0.97 的同时，仍有个别真人 p75 顶到
0.76~0.85（b02 就是）。这些样本如果混在主表里，会被平均掉；如果被拿去调阈值，
又会把阈值往"更松"推、把假货放进来。所以单独列成一份**评测集**，口径固定、
只用于回归和报告，不参与调参。

入集判据（任一命中即入，可多标签）：
  H1 grey_boundary : p75 >= 0.55            —— 已越过 exit_p(0.50)，接近报警线
  H2 soft_high     : grade2 占比 >= 0.5 且 p75 >= 0.45  —— 画面糊且分数偏高
  H3 size_edge     : 90 <= face_px < 130 且 p75 >= 0.45  —— 分辨率贴门槛
  H4 model_blind   : face_px >= 200 且 grade2 < 0.5 且 p75 >= 0.60
                     —— 画面不糊、脸也不小，分数还高：模型自身的盲区
  H5 derived       : 文件名带 soft1/2/3（派生软度）—— 永远单列，不进主表

用法：
    python tools/build_hard_cases.py            # 扫 L0 + B 全部视频
    python tools/build_hard_cases.py --only L0  # 只扫一边
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.probe_fake_dist import per_frame, post  # noqa: E402
from tools.probe_soft_levels import read_key, sample  # noqa: E402

WS = ROOT.parent
VIDEO = WS / "鉴真基线测试" / "视频"
OUT_CSV = WS / "鉴真基线测试" / "结果" / "真人难例集.csv"
URL = "http://127.0.0.1:20091/api/v1/detect/cascade"

PERSON_RE = re.compile(r"-(p\d{2}|b\d{2})")
VARIANT_RE = re.compile(r"_(office|src|mid|soft[123])-")


def median(xs: list[float]) -> float:
    xs = sorted(xs)
    if not xs:
        return float("nan")
    n = len(xs)
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2


def classify(row: dict) -> list[str]:
    tags: list[str] = []
    p75, g2, px = row["p75"], row["grade2_ratio"], row["face_px"]
    if p75 >= 0.55:
        tags.append("H1_grey_boundary")
    if g2 >= 0.5 and p75 >= 0.45:
        tags.append("H2_soft_high")
    if 90 <= px < 130 and p75 >= 0.45:
        tags.append("H3_size_edge")
    if px >= 200 and g2 < 0.5 and p75 >= 0.60:
        tags.append("H4_model_blind")
    if row["variant"] != "src" and row["variant"].startswith("soft"):
        tags.append("H5_derived")
    return tags


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", choices=["L0", "B"], default=None)
    args = ap.parse_args()

    key = read_key()
    if not key:
        print("[错误] 没读到 SHENYING_RECHECK_KEY（secrets.bat）")
        return 2

    dirs = [VIDEO / "L0", VIDEO / "B"]
    if args.only:
        dirs = [VIDEO / args.only]

    rows: list[dict] = []
    for d in dirs:
        if not d.exists():
            continue
        for p in sorted(d.glob("*.mp4")):
            name = p.name
            if "fake" in name or name.startswith(("R", "D")):
                continue                       # 只要真人
            ed, gs, px, patches = sample(p, want=8)
            if not patches:
                continue
            scores = per_frame(post(URL, key, patches)) or []
            if not scores:
                print(f"[跳过] {name}: 上游没回分")
                continue
            p75 = float(sorted(scores)[int(len(scores) * 0.75) - 1]) if scores else float("nan")
            m = PERSON_RE.search(name)
            v = VARIANT_RE.search(name)
            rows.append({
                "file": name,
                "person": m.group(1) if m else "?",
                "variant": v.group(1) if v else "?",
                "face_px": int(median([float(x) for x in px])),
                "edge_p50": round(median(ed), 4),
                "grade2_ratio": round(sum(1 for g in gs if g >= 2) / max(1, len(gs)), 2),
                "p75": round(p75, 4),
                "n_scores": len(scores),
            })
            r = rows[-1]
            r["buckets"] = ",".join(classify(r))
            print(f"{name:44s} px={r['face_px']:4d} edge={r['edge_p50']:.4f} "
                  f"g2={r['grade2_ratio']:.2f} p75={r['p75']:.4f} "
                  f"{r['buckets'] or '-'}", flush=True)

    hard = [r for r in rows if r["buckets"]]
    # 两类角色必须分开，否则派生样本会把"真人难例"冲淡成 29 条：
    #   hard_real       原始片段就难（可以拿去回归、可以拿来解释误报）
    #   derived_control 派生软度（只用来观察"软度→分数"敏感性，不进回归门槛）
    for r in hard:
        # mid 是 2026-12-03 加的：B-real--04_mid-b04（真人中距离 159~162px、p75 0.76），
        # 名字里带了距离标记而不是 office/src，漏掉它会把一条真正难的原始片段
        # 错分到 derived_control 里去（派生样本才不该进回归门槛）。
        src_like = r["variant"] in ("office", "src", "mid")
        r["role"] = "hard_real" if (src_like and any(
            t in r["buckets"] for t in ("H1_grey_boundary", "H2_soft_high", "H4_model_blind"))) \
            else "derived_control"

    OUT_CSV.parent.mkdir(parents=True, exist_ok=True)
    order = {"hard_real": 0, "derived_control": 1}
    with OUT_CSV.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["case_id", "role", "file", "person", "variant",
                                          "face_px", "edge_p50", "grade2_ratio", "p75",
                                          "buckets", "n_scores"])
        w.writeheader()
        for i, r in enumerate(sorted(hard, key=lambda x: (order.get(x["role"], 9), -x["p75"])), 1):
            r = dict(r)
            r["case_id"] = f"RH{i:02d}"
            w.writerow({k: r.get(k) for k in w.fieldnames})

    n_hard = sum(1 for r in hard if r["role"] == "hard_real")
    print(f"\n扫描 {len(rows)} 条 → 入集 {len(hard)} 条（hard_real {n_hard} / "
          f"derived_control {len(hard) - n_hard}）→ {OUT_CSV}")
    for tag in ("H1_grey_boundary", "H2_soft_high", "H3_size_edge", "H4_model_blind"):
        n = sum(1 for r in hard if tag in r["buckets"])
        print(f"  {tag:18s} {n} 条")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
