"""生成模型候选路径的自测（P1-1 第三级回退 + 12-11 发行包瘦身补充）。

钉住四件事：
1. 候选顺序：`$SHENYING_MODELS\face` → `程序\models\face` → 冻结版 exe 旁 →
   `程序\dist\ShenYingServer\models\face`（包内源码模式）→ 历史位置。
2. `old=None` 时不加历史位置（自检工具只查"包内位置"）。
3. `_resolve()` 取第一个真实存在的；`STRICT=1` 且设了环境变量时只认环境变量那份。
4. 发行包瘦身布局（`程序\models\face` 被删、只剩 `dist\...\models\face`）能解析到 dist。

用法：`python tools\\test_model_candidates.py`
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server.core.face import generated_scorer as gs  # noqa: E402

_fail = 0
_pass = 0


def check(cond: bool, name: str, extra: str = "") -> None:
    global _fail, _pass
    if cond:
        _pass += 1
        print(f"  [OK] {name}")
    else:
        _fail += 1
        print(f"  [XX] {name}{('  ' + extra) if extra else ''}")


def _names(cands) -> list[str]:
    return [str(p).lower() for p in cands]


def main() -> int:
    old_prog, old_env = gs._PROG, os.environ.get("SHENYING_MODELS")

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        prog = tmp / "程序"
        face = prog / "models" / "face"
        face.mkdir(parents=True)
        (face / "gend_feat.onnx").write_bytes(b"x" * 16)
        gs._PROG = prog

        print("== 候选顺序（不设环境变量）==")
        os.environ.pop("SHENYING_MODELS", None)
        c = _names(gs._candidates("gend_feat.onnx"))
        check(len(c) >= 3, "至少三条候选", str(len(c)))
        check(c[0].endswith(str(Path("程序") / "models" / "face" / "gend_feat.onnx").lower()),
              "第一条是 程序\\models\\face", c[0])
        check(any("dist" in x and "shenyingserver" in x and "models" in x for x in c),
              "包含 dist\\ShenYingServer\\models\\face 候选",
              str([x for x in c if "dist" in x]))
        check(c[0] != c[1], "没有重复条目")

        print("== old=None 时不加历史位置 ==")
        c_none = _names(gs._candidates("gend_feat.onnx", None))
        hist = str(prog.parent / "模型资源").lower()
        check(not any(x.startswith(hist) for x in c_none), "没有 模型资源 候选", str(c_none))
        c_old = _names(gs._candidates("gend_feat.onnx", prog.parent / "模型资源" / "gend_feat.onnx"))
        check(any(x.startswith(hist) for x in c_old), "传了 old 才加历史位置", str(c_old[-1]))

        print("== 环境变量优先 ==")
        envdir = tmp / "envmodels"
        (envdir / "face").mkdir(parents=True)
        (envdir / "face" / "gend_feat.onnx").write_bytes(b"y" * 8)
        os.environ["SHENYING_MODELS"] = str(envdir)
        c_env = _names(gs._candidates("gend_feat.onnx"))
        check(c_env[0].startswith(str(envdir).lower()), "环境变量那份排第一", c_env[0])
        check(str(gs._resolve("gend_feat.onnx")) == str(envdir / "face" / "gend_feat.onnx"),
              "_resolve 取环境变量那份", str(gs._resolve("gend_feat.onnx")))

        print("== STRICT：只认环境变量 ==")
        os.environ["SHENYING_MODELS_STRICT"] = "1"
        strict_path = gs._resolve("gend_feat.onnx")
        check(str(strict_path) == str(envdir / "face" / "gend_feat.onnx"),
              "STRICT=1 时返回环境变量候选（哪怕文件不存在也不回退）", str(strict_path))
        os.environ.pop("SHENYING_MODELS_STRICT", None)

        print("== 环境变量指到不存在的目录 → 回退 ==")
        os.environ["SHENYING_MODELS"] = str(tmp / "__nope__")
        r = gs._resolve("gend_feat.onnx")
        check(str(r) == str(face / "gend_feat.onnx"), "回退到 程序\\models\\face", str(r))
        os.environ.pop("SHENYING_MODELS", None)

        print("== 发行包瘦身布局（只有 dist 那份）==")
        (face / "gend_feat.onnx").unlink()
        distface = prog / "dist" / "ShenYingServer" / "models" / "face"
        distface.mkdir(parents=True)
        (distface / "gend_feat.onnx").write_bytes(b"z" * 32)
        r2 = gs._resolve("gend_feat.onnx")
        check(str(r2) == str(distface / "gend_feat.onnx"), "包内源码模式能解析到 dist 那份", str(r2))
        p = gs.paths()
        check(p.get("feat_ok") == "True", "paths() 报 feat_ok=True", str(p.get("feat_ok")))

        print("== 全都不存在 → 返回最该在的位置，不抛 ==")
        (distface / "gend_feat.onnx").unlink()
        r3 = gs._resolve("gend_feat.onnx")
        check(str(r3) == str(face / "gend_feat.onnx"), "返回第一条候选（不抛异常）", str(r3))

    gs._PROG = old_prog
    if old_env is None:
        os.environ.pop("SHENYING_MODELS", None)
    else:
        os.environ["SHENYING_MODELS"] = old_env

    print(f"\n结果：{_pass} 通过 / {_fail} 失败")
    return 0 if _fail == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
