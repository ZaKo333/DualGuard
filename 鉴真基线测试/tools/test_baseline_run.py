#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""test_baseline_run.py —— `baseline_run.py` 自测（不依赖外部套件）

为什么要有这个
--------------
外部套件的 key 现在有三处各说各话（`.env` / 进程环境变量 / `configs/server.yaml` 的空值），
直接跑会 403。但脚本本身的对错（抽帧、框脸、双路编码、CSV 口径、Δ 汇总）不该被外部鉴权拖住，
所以这里起一个**进程内的假端点**，把除"真模型分数"以外的每一环都验一遍。

    python test_baseline_run.py            # 全部用例
    python test_baseline_run.py -v         # 带详细输出

假端点的行为：`p_fake = (payload 字节数 % 97) / 100.0`
—— raw 是 PNG、pipe 是 JPEG，字节数不同，所以两列必然不同，能验出"有没有把同一张图发两遍"。
"""

from __future__ import annotations

import _thread
import base64
import csv
import json
import socketserver
import sys
import tempfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import baseline_run as br  # noqa: E402

ROOT = br.ROOT
FIXTURE = (ROOT / "鉴真模型" / "RealHuman-Detection-Suite-v2.0" / "RealHuman-Detection-Suite"
           / "rh-ai-detector" / "tests" / "fixtures" / "real_face.jpg")

PASS, FAIL, SKIP = [], [], []


def check(name: str, cond: bool, detail: str = "") -> None:
    (PASS if cond else FAIL).append(name)
    mark = "PASS" if cond else "FAIL"
    print(f"  [{mark}] {name}" + (f"  ({detail})" if detail and not cond else ""))


def skip(name: str, detail: str = "") -> None:
    SKIP.append(name)
    print(f"  [SKIP] {name}" + (f"  ({detail})" if detail else ""))


# ---------------------------------------------------------------- 假端点

class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # 安静
        pass

    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n)
        if self.headers.get("X-API-Key") != "test-key":
            self._json(403, {"code": 403, "data": None, "msg": "鉴权失败"})
            return
        try:
            body = json.loads(raw)
        except Exception:
            self._json(400, {"code": 400, "data": None, "msg": "bad json"})
            return
        if self.path.endswith("/detect/light"):
            frames = body.get("frames") or []
            per = [((len(f) % 97) / 100.0) for f in frames]
            self._json(200, {"code": 0, "data": {"per_frame": per, "p_fake": per[0] if per else None}})
        elif self.path.endswith("/detect/voice"):
            self._json(200, {"code": 0, "data": {
                "stages": {"voice_light": {"per_window": [0.11, 0.22]}},
                "audio": {"window_starts_s": [0.0, 4.04]},
            }})
        else:
            self._json(404, {"code": 404, "data": None, "msg": "no route"})

    def _json(self, code: int, obj: dict) -> None:
        blob = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(blob)))
        self.end_headers()
        self.wfile.write(blob)


class _Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True


def start_fake() -> tuple[str, _Server]:
    srv = _Server(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    _thread.start_new_thread(srv.serve_forever, ())
    return f"http://127.0.0.1:{port}", srv


# ---------------------------------------------------------------- 用例

def case_csv_schema(tmp: Path) -> None:
    print("\n[1] 单图跑分 → CSV 口径")
    if not FIXTURE.exists():
        skip("fixture 存在（缺外部套件 fixture，跳过）", str(FIXTURE))
        return
    code = br.main(["-i", str(FIXTURE), "--out", str(tmp), "--url", URL, "--key", "test-key", "--workers", "1"])
    check("退出码 0", code == 0, f"got {code}")
    csv_path = tmp / "real_face.csv"
    check("CSV 名为视频名（不带扩展名）", csv_path.exists(), str(csv_path))
    if not csv_path.exists():
        return
    with csv_path.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
        header = list(rows[0].keys()) if rows else []
    check("表头与约定一致", header == br.CSV_COLUMNS, str(header))
    check("写了一行", len(rows) == 1, str(len(rows)))
    if not rows:
        return
    r = rows[0]
    check("框到人脸", int(r["bbox_w"]) > 0 and int(r["bbox_h"]) > 0, str(r))
    check("raw 有分数", r["p_fake_raw"] != "", str(r))
    check("pipe 有分数", r["p_fake_pipe"] != "", str(r))
    check("两列不是同一张图", r["p_fake_raw"] != r["p_fake_pipe"],
          f"raw={r['p_fake_raw']} pipe={r['p_fake_pipe']}")
    check("conf 留空而不是 0", r["conf_raw"] == "" and r["conf_pipe"] == "")
    check("latency 有值", r["lat_raw_ms"] != "" and r["lat_pipe_ms"] != "")


def case_no_face(tmp: Path) -> None:
    print("\n[2] 无人脸帧 → p_fake 空串")
    import numpy as np
    blank = (np.random.RandomState(0).rand(240, 320, 3) * 40).astype("uint8")
    img = tmp / "blank.jpg"
    img.write_bytes(__import__("cv2").imencode(".jpg", blank)[1].tobytes())
    code = br.main(["-i", str(img), "--out", str(tmp / "noface"), "--url", URL,
                    "--key", "test-key", "--workers", "1"])
    check("退出码 0", code == 0, f"got {code}")
    p = tmp / "noface" / "blank.csv"
    check("CSV 已落盘", p.exists(), str(p))
    if p.exists():
        with p.open(newline="", encoding="utf-8") as f:
            row = next(csv.DictReader(f))
        check("p_fake 空串而非 0", row["p_fake_raw"] == "" and row["p_fake_pipe"] == "", str(row))
        check("bbox 也留空", row["bbox_x"] == "")


def case_small_face(tmp: Path) -> None:
    print("\n[3] 小人脸 → 只记 raw，pipe 留空")
    import cv2
    import numpy as np
    if not FIXTURE.exists():
        skip("fixture 存在（缺外部套件 fixture，跳过）")
        return
    face = cv2.imdecode(np.fromfile(str(FIXTURE), dtype=np.uint8), cv2.IMREAD_COLOR)
    small = cv2.resize(face, (80, 80), interpolation=cv2.INTER_AREA)
    canvas = np.full((400, 400, 3), 128, dtype="uint8")
    canvas[160:240, 160:240] = small
    p = tmp / "small_face.jpg"
    p.write_bytes(cv2.imencode(".jpg", canvas)[1].tobytes())
    br.main(["-i", str(p), "--out", str(tmp / "small"), "--url", URL, "--key", "test-key", "--workers", "1"])
    cp = tmp / "small" / "small_face.csv"
    if not cp.exists():
        check("CSV 已落盘", False, str(cp))
        return
    with cp.open(newline="", encoding="utf-8") as f:
        row = next(csv.DictReader(f))
    if row["bbox_w"] == "":
        check("小脸没检出（可接受，记为无证据行）", True)
        return
    face_px = min(int(row["bbox_w"]), int(row["bbox_h"]))
    if face_px < br.SMALL_FACE_PX:
        check(f"短边 {face_px}px < 96 → pipe 留空", row["p_fake_pipe"] == "", str(row))
        check("raw 仍记录", row["p_fake_raw"] != "", str(row))


def case_summarize(tmp: Path) -> None:
    print("\n[4] Δ 汇总（档位漂移）")
    raw = tmp / "sum"
    raw.mkdir(parents=True, exist_ok=True)
    samples = {
        "L0-real--01_office.csv": [("0.10", "")],
        "L2-real--01_office.csv": [("0.35", "")],
        "L0-fake-facefusion-01_office.csv": [("0.85", "")],
        "L2-fake-facefusion-01_office.csv": [("0.60", "")],
    }
    for name, vals in samples.items():
        with (raw / name).open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=br.CSV_COLUMNS, extrasaction="ignore")
            w.writeheader()
            for i, (pr, pp) in enumerate(vals):
                w.writerow({"frame_idx": i, "timestamp_s": i * 0.25, "p_fake_raw": pr,
                            "p_fake_pipe": pp, "conf_raw": "", "conf_pipe": "",
                            "bbox_x": 1, "bbox_y": 1, "bbox_w": 200, "bbox_h": 200,
                            "lat_raw_ms": 9, "lat_pipe_ms": 20, "grade": 0})
    out = tmp / "汇总"
    old = br.ROOT
    try:
        br.ROOT = tmp            # summarize 会写 ROOT/鉴真基线测试/结果/汇总
        code = br.summarize(raw, out)
    finally:
        br.ROOT = old
    check("退出码 0", code == 0, f"got {code}")
    md = out / "delta-summary.md"
    check("汇总已写出", md.exists(), str(md))
    if md.exists():
        text = md.read_text(encoding="utf-8")
        check("Δ_real(L2) = +0.25", "+0.2500" in text, text)
        check("Δ_fake(L2) = -0.25", "-0.2500" in text, text)
        check("判读给到「必须提示用户」", "必须提示用户" in text, text)
        check("口径提示按段统计", "统计单位是**段**" in text)


def case_missing_value_is_not_zero(tmp: Path) -> None:
    print("\n[5] 空值语义")
    check("empty(None) == ''", br.empty(None) == "")
    check("empty(0.0) == '0'", br.empty(0.0) == "0")
    check("empty(0) == '0'", br.empty(0) == "0")


def main() -> int:
    global URL
    tmp = Path(tempfile.mkdtemp(prefix="baseline_test_"))
    URL, srv = start_fake()
    print(f"假端点：{URL}")
    print(f"临时目录：{tmp}")
    try:
        case_csv_schema(tmp)
        case_no_face(tmp)
        case_small_face(tmp)
        case_summarize(tmp)
        case_missing_value_is_not_zero(tmp)
    finally:
        srv.shutdown()
    print("\n" + "=" * 56)
    print(f"通过 {len(PASS)} / 失败 {len(FAIL)} / 跳过 {len(SKIP)}")
    for n in FAIL:
        print(f"  ✘ {n}")
    return 0 if not FAIL else 1


URL = ""

if __name__ == "__main__":
    raise SystemExit(main())
