"""配置加载 —— client.yaml / server.yaml 的唯一入口。

放在 shared 下是因为客户端和服务端都要读，而且都要能从环境变量覆盖
（容器里挂载 yaml 不方便，部署时用环境变量更省事）。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "configs"


def _load_yaml(path: Path) -> dict:
    if not path.exists():
        return {}
    import yaml

    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def get(d: dict, path: str, default: Any = None) -> Any:
    """按 "a.b.c" 取值，缺任一层就返回 default。"""
    cur: Any = d
    for key in path.split("."):
        if not isinstance(cur, dict) or key not in cur:
            return default
        cur = cur[key]
    return cur


def load_client() -> dict:
    cfg = _load_yaml(CONFIG_DIR / "client.yaml")
    env_map = {
        "SHENYING_SERVER": "server.url",
        "SHENYING_TOKEN": "server.token",
        "SHENYING_FPS": "capture.fps",
    }
    env_types = {"capture.fps": float}
    for env, path in env_map.items():
        val = os.environ.get(env)
        if not val:
            continue
        conv = env_types.get(path)
        _set(cfg, path, conv(val) if conv else val)
    return cfg


def load_server() -> dict:
    """服务端配置。off 必须写成带引号的 "off"，否则 PyYAML 会解析成布尔 False。"""
    cfg = _load_yaml(CONFIG_DIR / "server.yaml")
    face = cfg.setdefault("face", {}) or {}
    face["backend"] = str(face.get("backend", "off"))
    aliases = {"false": "off", "none": "off", "no": "off", "0": "off", "": "off"}
    face["backend"] = aliases.get(face["backend"].strip().lower(), face["backend"].strip().lower())

    if os.environ.get("SHENYING_FACE_BACKEND"):
        b = os.environ["SHENYING_FACE_BACKEND"].strip().lower()
        face["backend"] = aliases.get(b, b)
    if os.environ.get("SHENYING_FACE_PLUGIN"):
        face["plugin_module"] = os.environ["SHENYING_FACE_PLUGIN"]
    if os.environ.get("SHENYING_FACE_REMOTE"):
        face["remote_url"] = os.environ["SHENYING_FACE_REMOTE"]
    if os.environ.get("SHENYING_TOKEN"):
        cfg.setdefault("auth", {})["token"] = os.environ["SHENYING_TOKEN"]
    if os.environ.get("SHENYING_DEMO") == "1":
        cfg.setdefault("debug", {})["demo_scores"] = True
    cfg["face"] = face
    return cfg


def _set(d: dict, path: str, value: Any) -> None:
    keys = path.split(".")
    cur = d
    for k in keys[:-1]:
        cur = cur.setdefault(k, {})
    cur[keys[-1]] = value
