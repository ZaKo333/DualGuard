"""首次运行的上传告知与同意记录。

为什么同意状态存在 `%LOCALAPPDATA%\\ShenYingGuard\\consent.json` 而不是仓库里的
`configs/client.yaml`：
1. 同意是「这台机器的这个用户」的事，把 exe 拷到别的机器上时不该带着别人的同意；
2. 程序不该去写可能只读的安装目录；
3. 撤回同意要能一键做到，删文件比改配置语义清楚。

版本号（`CONSENT_VERSION`）改了就视为需要重新同意——上传内容一旦变化，
之前那次同意就不该继续成立。
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

CONSENT_VERSION = "1"


def app_dir() -> Path:
    base = os.getenv("LOCALAPPDATA") or str(Path.home())
    return Path(base) / "ShenYingGuard"


def consent_path() -> Path:
    return app_dir() / "consent.json"


def load() -> dict:
    p = consent_path()
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        # 文件坏了就当没同意过：宁可多问一次，也不能默认用户已经同意
        return {}


def is_accepted(version: str = CONSENT_VERSION) -> bool:
    d = load()
    return bool(d.get("accepted")) and str(d.get("version")) == str(version)


def accepted_at() -> str:
    return str(load().get("accepted_at") or "")


def save_accepted(extra: dict | None = None) -> Path:
    d = {
        "version": CONSENT_VERSION,
        "accepted": True,
        "accepted_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    if extra:
        d.update(extra)
    p = consent_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def revoke() -> bool:
    """撤回同意：删掉记录文件。返回是否真的删了东西。"""
    p = consent_path()
    if p.exists():
        try:
            p.unlink()
            return True
        except OSError:
            return False
    return False
