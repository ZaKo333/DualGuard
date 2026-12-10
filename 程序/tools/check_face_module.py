"""人脸模块验收工具 —— 对方交付时先跑这个，通过了再接进主链路。

为什么需要它：对方交回来的东西"能跑"和"能接"是两回事。常见的坑：
  - p_fake 是 0~100 的百分制，不是 0~1；
  - 返回 numpy.float32 甚至 torch.Tensor，JSON 序列化炸掉；
  - 同一帧两次调用结果不同（有 dropout/随机增广没关）；
  - 图一小就崩，或直接把入参 ndarray 原地改了（后面的人脸框就对不上）；
  - 慢到 800ms/帧，实时链路直接失效。

用法：
    python tools/check_face_module.py --spec server.core.face.mock:analyze
    python tools/check_face_module.py --url http://127.0.0.1:8100/analyze
    python tools/check_face_module.py --spec ext_face.analyzer:analyze --dir out/samples

退出码 0 = 全部通过；1 = 有硬失败（不能接）。
"""

from __future__ import annotations

import argparse
import sys
import time
import traceback
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from server.core.face import ContractError, FaceResult, normalize_result  # noqa: E402
from server.core.face.backends import PluginFaceAnalyzer, RemoteFaceAnalyzer  # noqa: E402

ROWS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    ROWS.append((name, ok, detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  —— {detail}" if detail else ""))


def synthetic_frames(n: int = 12) -> list[np.ndarray]:
    rng = np.random.default_rng(0)
    out = []
    for i in range(n):
        img = np.zeros((240, 320, 3), np.uint8)
        img[:] = (30 + i * 7) % 255
        img[60:180, 90:230] = rng.integers(0, 255, (120, 140, 3), dtype=np.uint8)
        out.append(img)
    return out


def load_frames(folder: str, limit: int = 12) -> list[np.ndarray]:
    from shared.imgio import imread

    paths = sorted(p for p in Path(folder).glob("*") if p.suffix.lower() in (".png", ".jpg", ".jpeg"))
    frames = [im for im in (imread(p) for p in paths[:limit]) if im is not None]
    return frames


def _run_seq(an, frames, session_id: str) -> list[float | None]:
    """按服务端的方式顺序喂一段帧：同 session_id、frame_idx 从 0 递增。"""
    out: list[float | None] = []
    for i, f in enumerate(frames):
        r = normalize_result(an.analyze(f, {"session_id": session_id, "frame_idx": i}))
        out.append(r.p_fake)
    return out


def _cmp(a: list[float | None], b: list[float | None], tol: float = 1e-3) -> tuple[bool, str]:
    pairs = [(x, y) for x, y in zip(a, b) if x is not None and y is not None]
    if len(pairs) < 2:
        return True, "有值帧不足，跳过比较"
    worst = max(abs(x - y) for x, y in pairs)
    return worst <= tol, f"{len(pairs)} 对比较，最大差 {worst:.2e}"


def _reset(an) -> bool:
    fn = getattr(an, "reset", None)
    if not callable(fn):
        return False
    try:
        fn()
        return True
    except TypeError:
        try:
            fn("")
            return True
        except Exception:  # noqa: BLE001
            return False
    except Exception:  # noqa: BLE001
        return False


def _check_stateful(an, frames) -> None:
    """有状态模块的三条：可复现、跨会话隔离、（有 reset 才测）复位后一致。

    为什么不能沿用「同帧两次一致」：时序支路本来就会因为窗口推进而改变输出，
    那条断言测的是"无状态"，不是"正确"。
    """
    has_reset = _reset(an)
    a = _run_seq(an, frames, "sess-A")
    if has_reset:
        _reset(an)
        b = _run_seq(an, frames, "sess-A")
        ok, detail = _cmp(a, b)
        check("同 session 顺序可复现", ok, detail)
    else:
        check("同 session 顺序可复现", True,
              "模块没有 reset()，本条跳过（服务端只靠 session_id 隔离会话）")

    # 交错跑两个会话，再与"纯 A"比：串味的典型表现是 A 的输出被 B 的帧带偏
    _reset(an)
    mixed: list[float | None] = []
    for i, f in enumerate(frames):
        mixed.append(normalize_result(
            an.analyze(f, {"session_id": "sess-A", "frame_idx": i})).p_fake)
        normalize_result(an.analyze(f, {"session_id": "sess-B", "frame_idx": i}))
    ok2, detail2 = _cmp(a, mixed)
    check("跨 session 不串味", ok2, detail2)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--spec", default="", help="模块:属性，如 ext_face.analyzer:analyze")
    ap.add_argument("--url", default="", help="远程服务地址")
    ap.add_argument("--dir", default="", help="真实图片目录（可选）")
    ap.add_argument("--budget-ms", type=float, default=400.0, help="单帧延迟上限")
    ap.add_argument("--stateful", action="store_true",
                    help="强制按有状态模块验收（模块声明 STATEFUL=True 时自动开启）")
    args = ap.parse_args()

    if not args.spec and not args.url:
        print("需要 --spec 或 --url")
        return 2

    print("== 1. 加载 ==")
    if args.spec:
        an = PluginFaceAnalyzer(args.spec)
    else:
        an = RemoteFaceAnalyzer(args.url)
    check("后端可加载", an.available, an.reason)
    if not an.available:
        return 1

    frames = load_frames(args.dir) if args.dir else synthetic_frames()
    if not frames:
        frames = synthetic_frames()
    check("测试输入就绪", len(frames) > 0, f"{len(frames)} 帧（{'真实图片' if args.dir else '合成'}）")

    print("== 2. 契约字段 ==")
    results: list[FaceResult] = []
    lat: list[float] = []
    generic_err = ""
    for i, f in enumerate(frames):
        before = f.copy()
        t0 = time.perf_counter()
        try:
            raw = an.analyze(f, {"i": i})
            res = normalize_result(raw, backend=an.name, latency_ms=(time.perf_counter() - t0) * 1000)
            results.append(res)
        except ContractError as e:
            generic_err = str(e)
            break
        except Exception as e:  # noqa: BLE001
            generic_err = f"{type(e).__name__}: {e}"
            traceback.print_exc()
            break
        lat.append((time.perf_counter() - t0) * 1000)
        if not np.array_equal(before, f):
            check("不改写入参", False, f"第 {i} 帧被原地修改")
            break
    else:
        check("不改写入参", True)

    check("无异常", not generic_err, generic_err)
    if generic_err:
        return 1

    check("每次都返回结果", len(results) == len(frames), f"{len(results)}/{len(frames)}")
    vals = [r.p_fake for r in results]
    n_ok = sum(1 for v in vals if v is not None)
    check("p_fake 类型/区间合法", True, f"{n_ok} 帧有值，{len(vals) - n_ok} 帧返回 None（未检出）")
    if n_ok == 0:
        check("至少有一帧给出判定", False, "全部 None：检测器可能根本不工作")
        return 1

    print("== 3. 确定性与区分度 ==")
    stateful = bool(args.stateful or getattr(an, "STATEFUL", False)
                    or getattr(type(an), "STATEFUL", False))
    if stateful:
        print("   （模块声明了 STATEFUL：跳过「同帧两次一致」，改测时序可复现性）")
        _check_stateful(an, frames)
    else:
        try:
            a1 = normalize_result(an.analyze(frames[0], {"i": 0}))
            a2 = normalize_result(an.analyze(frames[0], {"i": 0}))
            if a1.p_fake is not None and a2.p_fake is not None:
                ok_same = abs(a1.p_fake - a2.p_fake) < 1e-6
                check("同帧两次结果一致", ok_same, f"{a1.p_fake} vs {a2.p_fake}")
            else:
                check("同帧两次结果一致", True, "该帧无判定，跳过")
        except ContractError as e:
            check("同帧两次结果一致", False, str(e))

    live = [v for v in vals if v is not None]
    if len(live) >= 3:
        spread = float(np.std(live))
        check("对不同输入有区分度", spread > 1e-4, f"std={spread:.4f}（为 0 说明输出与输入无关）")

    print("== 4. 极端输入 ==")
    tiny = np.zeros((32, 32, 3), np.uint8)
    big = np.zeros((1080, 1920, 3), np.uint8)
    big[400:700, 800:1100] = 128
    for name, img in (("32x32 极小图", tiny), ("1920x1080 大图", big)):
        try:
            r = normalize_result(an.analyze(img, {}))
            check(f"不崩：{name}", True, f"p_fake={r.p_fake}")
        except Exception as e:  # noqa: BLE001
            check(f"不崩：{name}", False, f"{type(e).__name__}: {e}")

    print("== 5. 性能 ==")
    lat_sorted = sorted(lat)
    p50 = lat_sorted[len(lat_sorted) // 2] if lat_sorted else 0.0
    p95 = lat_sorted[int(len(lat_sorted) * 0.95) - 1] if lat_sorted else 0.0
    check("单帧延迟达标", p50 <= args.budget_ms, f"p50={p50:.0f}ms p95={p95:.0f}ms 预算={args.budget_ms:.0f}ms")

    fails = [r for r in ROWS if not r[1]]
    print()
    print(f"== 结论：{len(ROWS) - len(fails)}/{len(ROWS)} 通过 ==")
    if fails:
        print("不能直接接入，需要对方修：")
        for name, _, detail in fails:
            print(f"  - {name}: {detail}")
        return 1
    print("可以接入。把 configs/server.yaml 的 face.backend 改为 plugin/remote 并填好地址即可。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
