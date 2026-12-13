# -*- coding: utf-8 -*-
"""演示前只读自检：四条一起看，比 git log 可靠。

2026-12-09 17:50 依据 2号 17:52 的教训（同一句"我验过了"，可能验的是源码模式、也可能是 exe，
`/healthz` 的 `uptime_s` 对不上就是证据）写的最小工具。**只读，不重启、不改任何东西。**

用法：
    python tools\\demo_precheck.py                         # 打 127.0.0.1:8000
    python tools\\demo_precheck.py --base http://127.0.0.1:8019
    python tools\\demo_precheck.py --token <token>           # 默认读 $SHENYING_TOKEN，再退 dev-token

退出码：0 全过 / 1 有 FAIL（SKIP 不算失败）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

OK, SKIP, FAIL = "PASS", "SKIP", "FAIL"
rows: list[tuple[str, str, str]] = []


def check(name: str, ok, detail: str = "", skip: bool = False) -> None:
    rows.append((name, SKIP if skip else (OK if ok else FAIL), detail))


def get(base: str, path: str, token: str, timeout: float = 10.0):
    req = urllib.request.Request(base + path, headers={"X-API-Key": token})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def model_on_disk() -> tuple[bool, str]:
    """按 generated_scorer 的候选顺序找 gend_feat.onnx，返回 (找到没, 说明)。

    只回答"模型文件在不在盘上/在哪个候选位置"——不做 SHA 校验（1.1GB 太大）。
    和 `/healthz` 的 generated_available 是两条信息：那条是"轴能不能用"，
    这条是"文件没拷"/"落在旧位置"这种打包问题。
    """
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from server.core.face.generated_scorer import _candidates  # noqa: PLC0415

        cands = [Path(p) for p in _candidates("gend_feat.onnx", None)]
    except Exception as exc:  # noqa: BLE001
        return False, f"候选表取不到：{type(exc).__name__}: {exc}"
    for p in cands:
        if p.is_file():
            try:
                mb = p.stat().st_size / 1048576
            except OSError:
                mb = 0.0
            return True, f"{p}（{mb:.0f}MB）"
    return False, "候选都不存在：" + " | ".join(str(p) for p in cands[:3])


def ascii_tmp_state() -> tuple[bool, str]:
    """YuNet 要一个**纯 ASCII 且可写**的目录落模型副本（第七轮 P0-1 的根因）。

    `shared.ascii_tmp` 里现在有三层：环境变量/hint → 六个标准目录 → subst 盘符兜底。
    这里只问最终结果，并把"落到哪儿了"打出来（subst 兜底时是 `X:\`，一眼能看出来）。
    """
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from shared import ascii_tmp  # noqa: PLC0415
        from shared.health_judge import ascii_verdict  # noqa: PLC0415

        d = ascii_tmp.ascii_tmpdir()
        lv, why = ascii_verdict(d)
        return lv != "fail", why
    except Exception as exc:  # noqa: BLE001
        return False, f"判定失败：{type(exc).__name__}: {exc}"


def front_state(h: dict) -> tuple[str, str]:
    """上游人脸检测器 + 上游自报降级，按 `shared/health_judge` 的口径判。

    返回 (级别, 说明)：ok / warn / fail。`/healthz` 缺键时说明"上游没接上"，
    这本身不算红（可能是没开会/没起上游），但如果检测器明说 none 就必须红。
    """
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from shared.health_judge import front_verdict  # noqa: PLC0415

        det = h.get("front_detector")
        deg = h.get("degraded")
        if "front_detector" not in h:
            return "warn", f"上游没报 front_detector（degraded={deg}），本次不判红"
        return front_verdict(det, deg)
    except Exception as exc:  # noqa: BLE001
        return "warn", f"判定失败：{type(exc).__name__}: {exc}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--token", default=os.environ.get("SHENYING_TOKEN") or "dev-token")
    a = ap.parse_args()
    base = a.base.rstrip("/")

    # --- 0. 本地：ASCII 临时目录（YuNet 读模型的落点，与 8000 无关，先查）
    _ok_ascii, _why_ascii = ascii_tmp_state()
    check("ASCII 临时目录可写（YuNet 要它）", _ok_ascii, _why_ascii)

    # --- 1. /healthz：活着、模型在、uptime 能反推启动时刻
    try:
        h = get(base, "/healthz", a.token)
        check("/healthz 200 & ok", h.get("ok") is True, f"ok={h.get('ok')}")
        check("generated 轴可用", h.get("generated_available") is True,
              str(h.get("generated_reason") or "")[:60])
        _ok_model, _detail_model = model_on_disk()
        check("生成模型文件在盘上（候选顺序）", _ok_model, _detail_model)
        _lv, _why = front_state(h)
        check("上游人脸检测器可用（front_detector）", _lv != "fail",
              f"{_lv}: {_why}" if _why else str(h.get("front_detector")))
        up = h.get("uptime_s")
        check("uptime_s 可读（用来对身份）", isinstance(up, (int, float)), f"{up}s" if up is not None else "缺")
    except Exception as e:  # noqa: BLE001
        check("/healthz", False, f"{type(e).__name__}: {e}".replace(a.token, "***"))
        print_report()
        return 1

    # --- 2. /api/model-info：融合四参数 + 复核间隔
    try:
        mi = get(base, "/api/model-info", a.token)
        fu = mi.get("fusion") or {}
        check("fusion.enter_p == 0.65", fu.get("enter_p") == 0.65, str(fu.get("enter_p")))
        check("fusion.exit_p == 0.50", fu.get("exit_p") == 0.50, str(fu.get("exit_p")))
        check("fusion.enter_hits == 3", fu.get("enter_hits") == 3, str(fu.get("enter_hits")))
        check("audio_ai_threshold ≥1.0（音频轴关闭，单模态 ×0.9）",
              float(fu.get("audio_ai_threshold") or 0) >= 1.0, str(fu.get("audio_ai_threshold")))
        rc = (mi.get("recheck") or {}).get("config") or {}
        iv = float(rc.get("interval_s") or 0)
        check("recheck.interval_s >= 6.0（没被压到排队）", iv >= 6.0, f"{iv}s（现行 12.0）")
    except Exception as e:  # noqa: BLE001
        check("/api/model-info", False, f"{type(e).__name__}: {e}".replace(a.token, "***"))

    # --- 3. /api/sessions：live 行的 counters 关键键（没会话就 SKIP）
#     12-12 起 counters 有八键（新增 silent_skips/degraded/upstream_timeout）；
#     老 exe 只有五键，所以这五项是**必须**、新三键只提示不判红。
    try:
        s = get(base, "/api/sessions", a.token)
        live = (s.get("live") or [])
        check("/api/sessions 有 sessions 别名", "sessions" in s, ",".join(sorted(s.keys()))[:60])
        if not live:
            check("live counters 关键键", True, "当前没有 live 会话", skip=True)
        else:
            row = live[0]
            c = row.get("counters") or {}
            want = {"face_frames", "no_result", "too_small", "patch_noface", "no_face_upstream"}
            miss = want - set(c)
            check("live counters 关键键", not miss,
                  f"缺 {sorted(miss)}" if miss else json.dumps(c, ensure_ascii=False))
            # 12-12 起 counters 有八键（新增 silent_skips/degraded/upstream_timeout）；
            # 老 exe 只有五键，所以多出来的只提示、不判红。
            extra = sorted(set(c) - want)
            if extra:
                check("counters 新增键（不强制）", True, "有 " + ",".join(extra), skip=True)
            rc2 = row.get("recheck") or {}
            if "no_face_2102" in rc2:
                check("no_face_upstream == recheck.no_face_2102",
                      c.get("no_face_upstream") == rc2.get("no_face_2102"),
                      f"{c.get('no_face_upstream')} vs {rc2.get('no_face_2102')}")
            check("live 行有 reason", bool(row.get("reason")), str(row.get("reason")))
            # 演示硬门禁：reason 不是 ok 就录不出东西。给它 20 秒热身（刚开会话必然 no_frames）。
            r = str(row.get("reason") or "")
            dur = float(row.get("duration_s") or 0.0)
            hint = {
                "no_frames": "客户端没发帧：确认采集壳在跑、目标窗口没被关",
                "face_too_small": "人脸太小：换近一点的窗口，或用「框选人脸」把脸圈进来",
                "no_result": "有脸但上游全判无效：看 no_face_upstream 与 patch_px_median",
                "no_face": "框里没找到人脸：换窗口或框选人脸（别采空白页/只显示头像的窗口）",
                "degraded": "画面被重度磨皮/降噪：关掉美颜或换个清晰画面，别在这儿摆脸",
                "upstream_timeout": "复核超时：等下一轮就行，不用重开采集",
                "patch_no_face": "（老值）等同 no_face",
                "too_few_frames": "帧太少：看 face_fps 与网络",
                "recheck_failed": "复核全失败：确认上游 20091 在跑、没被 429 顶掉",
            }.get(r, "")
            detail = r + (f" —— {hint}" if hint else "")
            if dur < 20:
                check("live reason == ok（够 20 秒再判）", True, f"{detail}；时长 {dur:.0f}s", skip=True)
            else:
                check("live reason == ok（演示硬门禁）", r == "ok", detail)
                # 静帧陷阱（2026-12-09 18:16 我自己踩的）：播放器窗口开着但视频放完了，
                # WGC 只在画面变化时给帧 → 76 秒只到 1 帧、reason=no_result、face_fps 0.03。
                fps = float(row.get("face_fps") or 0.0)
                check("live face_fps >= 3（静帧窗口不出帧）", fps >= 3.0,
                      f"{fps:.2f} fps —— 画面没在动：把视频播起来，或换动态画面/用 --motion 抖动靶子")
                # 画质这一格看 2 档，不看 degraded_ratio（1 档是本链路常态，恒 ≈1.0）。
                hr = row.get("heavy_ratio")
                if hr is None:
                    check("live heavy_ratio（脸太小会是 null）", True,
                          f"null；grades={row.get('grades')} —— 脸太小没评估档位，属正常", skip=True)
                else:
                    check("live heavy_ratio 非 null", True, f"{hr}（2 档占比；degraded_ratio 不当指标用）")

    except Exception as e:  # noqa: BLE001
        check("/api/sessions", False, f"{type(e).__name__}: {e}".replace(a.token, "***"))

    # --- 4. /api/stats + /api/stats/sessions：四格 KPI 的数据源
    try:
        st = get(base, "/api/stats?range=week", a.token)
        tot = st.get("totals") or {}
        for k in ("sessions", "ai_hits", "hit_rate", "degraded_ratio"):
            check(f"stats.totals 有 {k}", k in tot, str(tot.get(k)))
        ss = get(base, "/api/stats/sessions?limit=1", a.token)
        items = ss.get("items") or []
        if items:
            it = items[0]
            check("历史行有 reason", "reason" in it, str(it.get("reason")))
            check("历史行有 heavy_ratio 键", "heavy_ratio" in it, str(it.get("heavy_ratio")))
            check("历史行不含 first_frame_high_ms", "first_frame_high_ms" not in it,
                  "对外只认三票后的 first_alarm_ms")
        else:
            check("历史行字段", True, "账本还没有行", skip=True)
    except Exception as e:  # noqa: BLE001
        check("/api/stats 组合", False, f"{type(e).__name__}: {e}".replace(a.token, "***"))

    print_report()
    return 0 if all(r[1] != FAIL for r in rows) else 1


def print_report() -> None:
    w = max(len(r[0]) for r in rows) if rows else 10
    for name, status, detail in rows:
        print(f"  [{status}] {name.ljust(w)}  {detail}")
    n_ok = sum(1 for r in rows if r[1] == OK)
    n_skip = sum(1 for r in rows if r[1] == SKIP)
    n_fail = sum(1 for r in rows if r[1] == FAIL)
    print(f"\n合计 {len(rows)} 项：PASS {n_ok} / SKIP {n_skip} / FAIL {n_fail}")


if __name__ == "__main__":
    sys.exit(main())
