"""故意很慢的假上游：用来验收 B-4（复核超时根治）。

为什么需要它：验收要求"上游 sleep 10s 时，``face_fps`` 不掉、界面不出现
长时间「等待复核」"。真上游没有这个开关，所以起一个小服务模拟"慢但会回"。

用法：
    python tools\\fake_slow_upstream.py --port 20099 --delay 10

然后把服务端的复核地址指过来：
    set SHENYING_RECHECK_URL=http://127.0.0.1:20099/api/v1/detect/cascade
"""

from __future__ import annotations

import argparse
import json
import time
from http.server import BaseHTTPRequestHandler, HTTPServer


class Handler(BaseHTTPRequestHandler):
    delay = 10.0
    p_fake = 0.42

    def log_message(self, fmt, *args):  # noqa: D401 - 保持安静，日志由 print 自己打
        return

    def _send(self, code: int, obj: dict) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 - http.server 的命名约定
        if self.path.startswith("/api/health"):
            self._send(200, {"status": "ok", "version": "fake-slow"})
        else:
            self._send(404, {"code": 404, "msg": "接口不存在"})

    def do_POST(self) -> None:  # noqa: N802
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
        except Exception:  # noqa: BLE001
            pass
        if not self.path.startswith("/api/v1/detect/cascade"):
            self._send(404, {"code": 404, "msg": "接口不存在"})
            return
        t0 = time.time()
        print(f"[fake] 收到一批，先睡 {self.delay:.1f}s …", flush=True)
        time.sleep(self.delay)
        self._send(200, {
            "code": 0,
            "msg": "ok",
            "data": {
                "stages": {"light": {"p_fake": self.p_fake, "per_frame": [self.p_fake] * 6}},
                "final_verdict": "human" if self.p_fake < 0.5 else "ai",
                "confidence": "fake",
            },
        })
        print(f"[fake] 回了，用了 {time.time() - t0:.1f}s", flush=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=20099)
    ap.add_argument("--delay", type=float, default=10.0)
    ap.add_argument("--p", type=float, default=0.42)
    args = ap.parse_args()
    Handler.delay = args.delay
    Handler.p_fake = args.p
    srv = HTTPServer(("127.0.0.1", args.port), Handler)
    print(f"[fake] 慢上游已起：http://127.0.0.1:{args.port}/api/v1/detect/cascade "
          f"（每批延迟 {args.delay:.1f}s，p={args.p}）", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
