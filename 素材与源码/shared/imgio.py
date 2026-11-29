"""OpenCV 读写的中文路径补丁。

cv2.imwrite / cv2.imread 在 Windows 上直接吃 UTF-8 路径会静默失败（返回 False），
本机工作目录含中文（"设置\项目\素材与源码"），必须绕道 imencode + Python 文件 IO。
"""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np


def imwrite(path: str | Path, img: np.ndarray, quality: int | None = None) -> bool:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    ext = (p.suffix or ".png").lower()
    params: list[int] = []
    if quality is not None:
        if ext in (".jpg", ".jpeg"):
            params = [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)]
        elif ext == ".png":
            params = [int(cv2.IMWRITE_PNG_COMPRESSION), int(quality)]
    ok, buf = cv2.imencode(ext, img, params)
    if not ok:
        return False
    p.write_bytes(buf.tobytes())
    return True


def imread(path: str | Path, flags: int = cv2.IMREAD_COLOR) -> np.ndarray | None:
    p = Path(path)
    if not p.exists():
        return None
    data = np.frombuffer(p.read_bytes(), dtype=np.uint8)
    if data.size == 0:
        return None
    return cv2.imdecode(data, flags)


def encode_jpeg(img: np.ndarray, quality: int = 80) -> bytes:
    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
    if not ok:
        raise RuntimeError("JPEG 编码失败")
    return buf.tobytes()


def decode_image(data: bytes) -> np.ndarray | None:
    arr = np.frombuffer(data, dtype=np.uint8)
    return cv2.imdecode(arr, cv2.IMREAD_COLOR) if arr.size else None
