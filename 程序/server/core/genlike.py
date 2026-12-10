"""「整脸生成」频域轴（2026-12-03 接入复核）。

用途只有一个：**提示**。它不进融合加权、不改 `level`、不参与告警门槛。
原因写在最前面，免得后来人误用：

    这条轴在 PNG 原图上 AUC 0.998，但把生成图灌进我们自己的上传链路
    （JPEG q90 + 会议 H.264 4:2:0）之后，按清晰度分层只剩 0.506
    （见 tools/probe_chan_reencode.py 的实测）。也就是说它分的主要是
    "有没有被 4:2:0 压过"，而不是"是不是生成的"。

所以它现在的定位是**采集侧证据**：把数值和结论留在回包与日志里，
等有"同链路压缩过的整脸生成"语料再决定要不要给权重。任何人在没有新数据
之前把它接进 `fusion`，都是在用未验证的信号给真人定罪。

三个量（都由 `server.core.spsl.evidence()` 给）：
    chan_hf   色度高频 ÷ Y 高频      —— 偏高＝疑似生成（也可能只是没被压缩）
    P1_hf_lf  SPSL 的高/低频能量比    —— 偏低＝高频被抹掉（翻拍、强降噪、模糊）
    lap_var   Laplacian 方差          —— 清晰度协变量；**没有它，前两个都不可信**
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


@dataclass
class GenLikeConfig:
    enabled: bool = True
    # 判"疑似生成"：chan_hf 超过真人 p95（本机会议链路标定值）
    chan_hf_p95: float = 0.4021
    # 判"高频被抹掉"：P1 低于真人 p05
    p1_p05: float = -0.9244
    # 清晰度门槛：lap_var 低于真人 p05 时，这条轴不下结论。
    # 2026-12-03 修正：最初填的是真人中位数 492，结果真人 224 帧里 110 帧被判
    # "清晰度不足"——闸门把门关死了。门槛该拦的是"糊到看不清"的帧，
    # 所以取 p05（218），而不是 p50。
    lap_var_min: float = 218.2
    note: str = ""


def load_baseline(path: Path | None = None) -> dict:
    """读 `configs/genlike_baseline.json`（由 tools/calibrate_genlike.py 生成）。

    刻意用 `utf-8-sig`：这个文件一旦被 PowerShell 的 `Set-Content` 写过就会带 BOM，
    而带 BOM 时 `json.loads` 直接抛 JSONDecodeError → 基线静默变成 {}，阈值全落回默认值。
    2026-12-03 踩过一次，靠日志里 `n=None` 才发现。
    """
    p = path or (Path(__file__).resolve().parents[2] / "configs" / "genlike_baseline.json")
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception:                                     # noqa: BLE001
        return {}


def config_from_baseline(base: dict | None = None) -> GenLikeConfig:
    base = base if base is not None else load_baseline()
    cfg = GenLikeConfig()
    feats = (base or {}).get("features") or {}
    if "chan_hf" in feats:
        cfg.chan_hf_p95 = float(feats["chan_hf"].get("p95", cfg.chan_hf_p95))
    if "P1_hf_lf" in feats:
        cfg.p1_p05 = float(feats["P1_hf_lf"].get("p05", cfg.p1_p05))
    if "lap_var" in feats:
        # 取 p05 而不是 p50：p50 会让一半真人帧"清晰度不足"，等于闸门关死
        cfg.lap_var_min = float(feats["lap_var"].get("p05", cfg.lap_var_min))
    cfg.note = f"基线 n={base.get('n_frames')}"
    return cfg


def evaluate(ev: dict, cfg: GenLikeConfig | None = None) -> dict:
    """把三个量判成一个状态。`ev` 里缺量时返回 unknown，不猜。"""
    cfg = cfg or config_from_baseline()
    if not cfg.enabled:
        return {"state": "disabled", "reason": "开关关闭"}

    chan = ev.get("chan_hf")
    p1 = ev.get("P1_hf_lf")
    lap = ev.get("lap_var")
    if chan is None or p1 is None or lap is None:
        return {"state": "unknown", "reason": "缺量（没算出 chan_hf/P1/lap_var）",
                "chan_hf": chan, "p1_hf_lf": p1, "lap_var": lap}

    chan, p1, lap = float(chan), float(p1), float(lap)
    out = {"chan_hf": round(chan, 4), "p1_hf_lf": round(p1, 4), "lap_var": round(lap, 1)}

    if lap < cfg.lap_var_min:
        # 画面本身不够清晰，前两个量的含义会被清晰度污染，宁可不说话。
        return {**out, "state": "unknown",
                "reason": f"lap_var {lap:.0f} < 真人 p05 {cfg.lap_var_min:.0f}，本轴不下结论"}

    if chan >= cfg.chan_hf_p95:
        return {**out, "state": "gen_like",
                "reason": f"色度高频 {chan:.3f} ≥ 真人 p95 {cfg.chan_hf_p95:.3f}（未经同链路验证，仅提示）"}
    if p1 <= cfg.p1_p05:
        return {**out, "state": "flat_like",
                "reason": f"高频比 {p1:.3f} ≤ 真人 p05 {cfg.p1_p05:.3f}（翻拍/强降噪/模糊，皆有可能）"}
    return {**out, "state": "normal", "reason": "两轴都在真人分位点以内"}
