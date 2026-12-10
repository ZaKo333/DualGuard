"""人脸通道后端选择：按配置依次尝试，第一个可用的胜出；全都不可用就 off。

降级顺序固定为 plugin → remote → baseline，理由是"离主系统越近越快"：
进程内插件 < 本地 HTTP < 本地基线模型。顺序写死而不是配置化，
是为了避免有人为了省事把 remote 放第一位，结果每次判定多花 20ms 网络往返。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .backends import BaselineFaceAnalyzer, PluginFaceAnalyzer, RemoteFaceAnalyzer
from .base import FaceAnalyzer, NullFaceAnalyzer
from .recheck_backend import RecheckFaceAnalyzer

ORDER = ("plugin", "remote", "baseline")


@dataclass
class FaceChain:
    analyzer: FaceAnalyzer
    attempts: list[dict] = field(default_factory=list)

    @property
    def available(self) -> bool:
        return bool(self.analyzer.available)

    def info(self) -> dict:
        return {
            "backend": self.analyzer.name,
            "available": self.analyzer.available,
            "reason": self.analyzer.reason,
            "attempts": self.attempts,
        }


def build_face_chain(cfg: dict) -> FaceChain:
    """cfg 为 server.yaml 的 face 段。"""
    # PyYAML 会把裸写的 off 解析成布尔 False，这里做一次归一化，
    # 避免配置写成 `backend: off`（没加引号）就静默变成 "false" 这种不存在档位。
    want = str(cfg.get("backend", "off")).strip().lower()
    want = {"false": "off", "none": "off", "no": "off", "0": "off", "": "off"}.get(want, want)
    attempts: list[dict] = []

    def make(name: str) -> FaceAnalyzer:
        if name == "plugin":
            return PluginFaceAnalyzer(str(cfg.get("plugin_module", "")))
        if name == "remote":
            return RemoteFaceAnalyzer(
                str(cfg.get("remote_url", "")), int(cfg.get("timeout_ms", 400))
            )
        if name == "baseline":
            return BaselineFaceAnalyzer(str(cfg.get("model_dir", "")))
        if name == "recheck":
            # 复核器档：主链路不调模型，取最近一次低频复核结论；绑定在会话建立时完成
            return RecheckFaceAnalyzer(float(cfg.get("recheck_stale_s", 8.0)))
        return NullFaceAnalyzer()

    if want == "off":
        return FaceChain(NullFaceAnalyzer("配置为 off，人脸通道未启用"), attempts)

    order = ORDER if want == "auto" else (want,)
    for name in order:
        try:
            a = make(name)
        except Exception as e:  # noqa: BLE001
            attempts.append({"backend": name, "available": False, "reason": f"{type(e).__name__}: {e}"})
            continue
        attempts.append({"backend": name, "available": a.available, "reason": a.reason})
        if a.available:
            return FaceChain(a, attempts)

    return FaceChain(
        NullFaceAnalyzer("全部人脸后端不可用，已降级为 off；可用 /api/model-info 查看每档失败原因"),
        attempts,
    )
