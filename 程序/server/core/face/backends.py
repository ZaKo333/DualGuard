"""人脸通道的几个具体后端：进程内插件 / 远程 HTTP / 兜底基线。"""

from __future__ import annotations

import importlib
import io
import json
import time
import urllib.request
import uuid

import numpy as np

from .base import ContractError, FaceAnalyzer, FaceResult, normalize_result


class PluginFaceAnalyzer(FaceAnalyzer):
    """形态 A：对方给一个 Python 模块，进程内直接调。

    spec 形如 "ext_face.analyzer:analyze"（模块:属性）。属性可以是
    函数 fn(frame_bgr, meta) -> dict，也可以是类（需带 analyze 方法）。
    """

    def __init__(self, spec: str):
        self.name = "plugin"
        self._spec = spec
        self._fn = None
        self._obj = None
        self._mod = None
        self.available = False
        try:
            mod_name, _, attr = spec.partition(":")
            if not mod_name or not attr:
                raise ValueError(f"spec 应形如 'pkg.module:attr'，收到 {spec!r}")
            mod = importlib.import_module(mod_name)
            self._mod = mod
            target = getattr(mod, attr)
            if isinstance(target, type):
                inst = target()
                self._obj = inst
                if hasattr(inst, "warmup"):
                    inst.warmup()
                if not hasattr(inst, "analyze"):
                    raise ValueError(f"{spec} 是类但没有 analyze 方法")
            elif callable(target):
                self._fn = target
            else:
                raise ValueError(f"{spec} 既不是函数也不是类")
            # 有状态时序支路：模块级 STATEFUL 是给验收脚本看的（函数形态时类上没有这个属性，
            # 只能从模块上取；实例上的同名属性优先，方便一个模块装多个后端）。
            if self._obj is not None:
                self.STATEFUL = bool(getattr(self._obj, "STATEFUL", False)
                                     or getattr(type(self._obj), "STATEFUL", False))
            else:
                self.STATEFUL = bool(getattr(mod, "STATEFUL", False))
            self.available = True
        except Exception as e:  # noqa: BLE001
            self.reason = f"插件加载失败：{type(e).__name__}: {e}"

    def analyze(self, frame_bgr: np.ndarray, meta: dict) -> FaceResult | None:
        t0 = time.perf_counter()
        try:
            if self._obj is not None:
                raw = self._obj.analyze(frame_bgr, meta)
            else:
                raw = self._fn(frame_bgr, meta)
            ms = (time.perf_counter() - t0) * 1000
            return normalize_result(raw, backend=self.name, latency_ms=ms)
        except ContractError as e:
            raise
        except Exception as e:  # noqa: BLE001
            raise ContractError(f"插件执行异常：{type(e).__name__}: {e}") from e

    def close(self) -> None:
        if self._obj is not None and hasattr(self._obj, "close"):
            try:
                self._obj.close()
            except Exception:  # noqa: BLE001
                pass

    def reset(self, session_id: str | None = None) -> None:
        """清时序窗口。函数形态的插件把 reset 写在模块里，类形态的写在实例上。"""
        for holder in (self._obj, self._mod):
            fn = getattr(holder, "reset", None) if holder is not None else None
            if callable(fn):
                try:
                    fn(session_id)
                except TypeError:
                    try:
                        fn()
                    except Exception:  # noqa: BLE001
                        pass
                except Exception:  # noqa: BLE001
                    pass
                return


class RemoteFaceAnalyzer(FaceAnalyzer):
    """形态 B：对方自己跑一个 HTTP 服务（独立进程/独立机器/独立显卡）。

    这样即使对方用 TensorFlow 或别的重框架，也不会污染本服务的依赖。
    """

    def __init__(self, url: str, timeout_ms: int = 400):
        self.name = "remote"
        self._url = url
        self._timeout = max(0.05, timeout_ms / 1000.0)
        self.available = bool(url)
        self.reason = "" if url else "未配置 remote_url"
        if self.available:
            self._probe()

    def _probe(self) -> None:
        """探活：不看 200，看能不能聊。连不上就直接判不可用。"""
        try:
            req = urllib.request.Request(self._url.replace("/analyze", "/healthz"), method="GET")
            with urllib.request.urlopen(req, timeout=self._timeout) as r:  # noqa: S310
                r.read(256)
        except Exception as e:  # noqa: BLE001
            # /healthz 没有也算活，只要不是连接错误
            if isinstance(e, urllib.error.URLError) and "refused" in str(e).lower():
                self.available = False
                self.reason = f"远程服务连不上：{e}"

    def analyze(self, frame_bgr: np.ndarray, meta: dict) -> FaceResult | None:
        import cv2

        ok, buf = cv2.imencode(".jpg", frame_bgr, [int(cv2.IMWRITE_JPEG_QUALITY), 90])
        if not ok:
            raise ContractError("JPEG 编码失败")
        data = buf.tobytes()

        boundary = "----sv" + uuid.uuid4().hex
        body = io.BytesIO()
        body.write(f"--{boundary}\r\n".encode())
        body.write(b'Content-Disposition: form-data; name="meta"\r\n\r\n')
        body.write(json.dumps(meta, ensure_ascii=False).encode() + b"\r\n")
        body.write(f"--{boundary}\r\n".encode())
        body.write(b'Content-Disposition: form-data; name="file"; filename="f.jpg"\r\n')
        body.write(b"Content-Type: image/jpeg\r\n\r\n")
        body.write(data + b"\r\n")
        body.write(f"--{boundary}--\r\n".encode())

        req = urllib.request.Request(
            self._url,
            data=body.getvalue(),
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            method="POST",
        )
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=self._timeout) as r:  # noqa: S310
                raw = json.loads(r.read().decode("utf-8"))
        except Exception as e:  # noqa: BLE001
            raise ContractError(f"远程调用失败：{type(e).__name__}: {e}") from e
        ms = (time.perf_counter() - t0) * 1000
        return normalize_result(raw, backend=self.name, latency_ms=ms)


class BaselineFaceAnalyzer(FaceAnalyzer):
    """兜底方案（我方自备）：开源预训练权重。

    当前为占位。真要做时按以下顺序落地，任一条通了就能顶替对方：
      1. 检测：YuNet(onnxruntime, ~340KB) 或 RetinaFace —— 只负责框脸对齐；
      2. 分类：CLIP/ViT 系深伪检测权重（如 DeepfakeBench 内的 FF++ 训练权重），
         转 ONNX 后 onnxruntime-gpu 推理；
      3. 输入必须是 224x224 的原始分辨率人脸 + 高频残差支路，
         不能用 28x28 灰度（v1 的硬伤，物理上丢失了融合伪影）。
    """

    name = "baseline"

    def __init__(self, model_dir: str = ""):
        self.available = False
        self.reason = "兜底权重未接入（P1 待实现，见类文档）"
        self._model_dir = model_dir

    def analyze(self, frame_bgr: np.ndarray, meta: dict) -> FaceResult | None:
        return None
