# -*- coding: utf-8 -*-
"""`PetPublisher` 的送达行为：告警类重试、普通状态只留最新一条。

为什么值得一测：演练期 2号 会掐 8000 重启，如果恰好掐在「红球」那一条上，
前端什么都收不到，而日志里只有一行 `failed += 1`——静默、难查。2026-12-09
起告警类事件重试 3 次（0.2s / 0.6s 退避），普通状态事件仍然只发一次。
"""
from __future__ import annotations

import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.core.pet_publish import PetPublisher, _is_important  # noqa: E402

PASS = FAIL = 0


def check(name: str, cond: bool, extra: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [ok] {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name}" + (f" — {extra}" if extra else ""))


class Stub:
    """记录收到的请求；可以设定前 N 次回 500，之后回 200。"""

    def __init__(self) -> None:
        self.got: list[dict] = []
        self.fail_first = 0
        self.codes: list[int] = []
        stub = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self):  # noqa: N802
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n)
                if len(stub.codes) < stub.fail_first:
                    stub.codes.append(500)
                    self.send_response(500)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                stub.codes.append(200)
                try:
                    stub.got.append(json.loads(raw.decode("utf-8")))
                except Exception:  # noqa: BLE001
                    stub.got.append({})
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *a):  # 安静
                pass

        self.srv = HTTPServer(("127.0.0.1", 0), H)
        self.port = self.srv.server_address[1]
        self.thread = threading.Thread(target=self.srv.serve_forever, name="stub", daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *a):
        self.srv.shutdown()
        self.srv.server_close()


def wait_until(pred, timeout: float = 5.0) -> bool:
    t0 = time.time()
    while time.time() - t0 < timeout:
        if pred():
            return True
        time.sleep(0.02)
    return False


def main() -> int:
    print("== 判据函数 ==")
    check("status=alert 算重要", _is_important({"status": "alert"}))
    check("message_level=danger 算重要", _is_important({"message_level": "danger"}))
    check("level=high 算重要", _is_important({"level": "high"}))
    check("status=idle 不算重要", not _is_important({"status": "idle", "message_level": "info"}))
    check("空 dict 不算重要", not _is_important({}))

    print("== 普通事件：失败一次就丢，不重试 ==")
    with Stub() as stub:
        stub.fail_first = 1
        pub = PetPublisher(f"http://127.0.0.1:{stub.port}", timeout=2.0).start()
        pub.publish({"status": "idle", "message_level": "info"})
        ok = wait_until(lambda: pub.failed >= 1, 4.0)
        pub.close()
        time.sleep(0.2)
        check("失败计数 +1", ok, f"failed={pub.failed}")
        check("没有重试（请求只到 1 次）", len(stub.codes) == 1, f"实际 {len(stub.codes)}")
        check("正文没送达", stub.got == [], f"实际 {stub.got}")

    print("== 告警事件：500 之后重试，最终送达 ==")
    with Stub() as stub:
        stub.fail_first = 2
        pub = PetPublisher(f"http://127.0.0.1:{stub.port}", timeout=2.0).start()
        ev = {"status": "alert", "message_level": "danger", "message": "对方要卡号"}
        pub.publish(ev)
        ok = wait_until(lambda: bool(stub.got), 6.0)
        pub.close()
        time.sleep(0.2)
        check("告警最终送达", ok, f"codes={stub.codes}")
        check("送达的是那一条告警", bool(stub.got) and stub.got[-1].get("message") == "对方要卡号", f"实际 {stub.got}")
        check("失败 2 次 + 成功 1 次 = 3 个请求", len(stub.codes) == 3, f"实际 {stub.codes}")

    print("== 告警事件：连续失败 3 次后放弃，不无限重试 ==")
    with Stub() as stub:
        stub.fail_first = 99
        pub = PetPublisher(f"http://127.0.0.1:{stub.port}", timeout=2.0).start()
        pub.publish({"status": "alert", "message_level": "danger"})
        ok = wait_until(lambda: pub.failed >= 3, 8.0)
        pub.close()
        time.sleep(0.2)
        check("失败计数到 3", ok, f"failed={pub.failed}")
        check("请求总数就是 3", len(stub.codes) == 3, f"实际 {len(stub.codes)}")

    print("== 一条成功之后计数正确 ==")
    with Stub() as stub:
        pub = PetPublisher(f"http://127.0.0.1:{stub.port}", timeout=2.0).start()
        pub.publish({"status": "listening", "message_level": "info"})
        ok = wait_until(lambda: pub.sent >= 1, 5.0)
        pub.close()
        check("sent +1", ok, f"sent={pub.sent}")
        check("last_ok_at 被记下", pub.last_ok_at > 0, f"实际 {pub.last_ok_at}")

    print(f"\n结果：{PASS} 通过 / {FAIL} 失败")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
