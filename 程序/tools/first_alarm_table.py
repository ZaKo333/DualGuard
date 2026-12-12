# -*- coding: utf-8 -*-
"""首警时间对照表：给定 face_p，告警要等几个批次、几秒。

用途：演示编排要把"录像多长"定下来时，别靠猜。跑这个脚本，拿当前
`configs/server.yaml` 的 fusion 段与 `interval_s` 现算一遍。

    python tools/first_alarm_table.py

前提与线上一致：
  - 只有画面一路（`audio_ai_threshold` 现在 1.01，会议链路的人声永远不够门槛
    ⇒ `Fuser` 走单模态 ×0.9）
  - 复核间隔 = `interval_s`（现在 6.0 秒一个批次）
  - 每批喂同一个 `face_p`：即"这段视频一直在播"的最真实场景

要点（2026-12-09 实算，enter_p=0.65 / enter_hits=3 / alpha=0.35 / strong_p=0.93）：

  | face_p | 首警批次 | 秒 |
  |---|---|---|
  | ≥ 0.93 | 2 | 12 |
  | 0.73 ~ 0.92 | 3 | 18 |
  | ≤ 0.72 | 永不 | — |

  为什么 ≤0.72 永不告警：单模态 fused = 0.9×p，EMA 第一个批次就直接等于它
  （`ema is None -> fused`，没有从 0.30 慢慢爬这回事），p=0.72 → 0.648，
  永远差 0.002 到 0.65。

**别再用"从 0.30 起步、每批加一点"的假模型估时长** —— 那样会算出 6~8 批（36~48 秒），
比真实慢三倍。2026-12-09 我就是这么估错过一次。
"""
import os
import sys

import yaml

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from server.core.fusion import FusionConfig, Fuser  # noqa: E402


def _cfg():
    root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    cfg_all = yaml.safe_load(open(os.path.join(root, "configs", "server.yaml"),
                                  encoding="utf-8")) or {}
    fus = cfg_all.get("fusion") or {}
    # 复核批次间隔以 recheck.interval_s 为准（2026-12-12 线上已是 12.0），老配置回落到 session/client
    iv = float((cfg_all.get("recheck") or {}).get("interval_s")
               or (cfg_all.get("session") or {}).get("interval_s")
               or (cfg_all.get("client") or {}).get("interval_s") or 6.0)
    return fus, iv


def first_alarm(face_p: float, fus: dict, iv: float, max_batches: int = 40):
    """返回 (批次, 秒, ema)；永不告警返回 (None, None, 最终 ema)。"""
    f = Fuser(FusionConfig(**fus))
    t = 0.0
    for b in range(1, max_batches + 1):
        t += iv
        out, alert = f.update(face_p=face_p, audio_p=None, now=t)
        if alert:
            return b, t, out.get("ema")
    return None, None, f.st.ema


def replay(seq: list[float], fus: dict, iv: float, kind: str = "p_fake"):
    """按真实 p_fake 序列喂 Fuser，返回 (批次, 秒, ema, 逐轮明细)。

    2号 12-12 的教训：表里假设"第 1 轮就拿目标分"，但真实片段前两轮只有 0.5~0.6
    （片头/转场），要多两批才爬到 0.69+，实测首警因此比表晚 ~12 秒。
    """
    f = Fuser(FusionConfig(**fus))
    t = 0.0
    rows = []
    for b, p in enumerate(seq, 1):
        t += iv
        # `kind="fused"`：2号 20:23 贴的那串（0.567/0.649/…）是 `/ws/view` 里**融合后**的 p，
        # 已经乘过 0.9 的单模态折；直接当 p_fake 喂会再乘一次，把首警推后一轮。
        face_p = float(p) / 0.9 if kind == "fused" else float(p)
        out, alert = f.update(face_p=face_p, audio_p=None, now=t)
        rows.append((b, t, float(p), out.get("ema"), out.get("level")))
        if alert:
            return b, t, out.get("ema"), rows
    return None, None, f.st.ema, rows


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--seq", default="",
                    help="真实 p_fake 序列，逗号分隔，如 0.63,0.72,0.77,0.81")
    ap.add_argument("--seq-kind", default="p_fake", choices=("p_fake", "fused"),
                    help="序列是上游原始分（p_fake）还是 /ws/view 里的融合分（fused）")
    ap.add_argument("--interval", type=float, default=0.0,
                    help="覆盖批次间隔（秒）；实测「首轮立刻、之后每 5.5s」时用它复算")
    a = ap.parse_args(argv)

    fus, iv = _cfg()
    print(f"fusion      = {fus}")
    print(f"interval_s  = {iv}")
    print()

    if a.seq:
        seq = [float(x) for x in a.seq.replace("，", ",").split(",") if x.strip()]
        b, secs, ema, rows = replay(seq, fus, (a.interval or iv), a.seq_kind)
        print(f"seq-kind={a.seq_kind}  interval={a.interval or iv}s")
        print(f"{'轮':>3} {'秒':>6} {'输入':>7} {'ema':>7} {'level':>6}")
        for r in rows:
            print(f"{r[0]:3d} {r[1]:6.0f} {r[2]:7.2f} {(r[3] or 0):7.3f} {str(r[4] or ''):>6}")
        if b is None:
            print(f"\n本次不告警：{len(seq)} 轮后 ema={ema:.3f}")
        else:
            print(f"\n首警：第 {b} 轮 / {secs:.0f} 秒（ema={ema:.3f}）")
        return 0

    enter_p = float(fus.get("enter_p") or 0.65)
    print(f"{'face_p':>7} {'批次':>4} {'秒':>6} {'ema@告警':>9} {'预热':>4}")
    for i in range(60, 100):
        p = i / 100.0
        b, secs, ema = first_alarm(p, fus, iv)
        # 「预热批」= ema 还没进带的批次数（这几批只是把 EMA 抬上去，不投票）
        warm = 0
        if b is not None:
            f = Fuser(FusionConfig(**fus))
            for k in range(1, b + 1):
                out, alert = f.update(face_p=p, audio_p=None, now=k * iv)
                if float(out.get("ema") or 0) < enter_p:
                    warm = k
                if alert:
                    break
        if b is None:
            print(f"{p:7.2f} {'—':>4} {'永不':>6} {ema:9.3f} {'—':>4}")
        else:
            print(f"{p:7.2f} {b:4d} {secs:6.0f} {ema:9.3f} {warm:4d}")
    print()
    print('预热=0 表示该 p 从第一批就进带（ema 首轮就 = 0.9p >= enter_p）。')
    print('真实片段前两批往往只有 0.55~0.65（片头/转场），那两批只抬 EMA 不投票，')
    print('用 --seq 回放实测序列才看得到，例：')
    print('  --seq 0.567,0.649,0.692,0.731,0.748,0.752 --seq-kind fused --interval 5.55')
    print('  → 第 6 轮 / 33 秒（2 批预热 + 4 批达标）')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
