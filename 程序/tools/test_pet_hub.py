# -*- coding: utf-8 -*-
"""PetHub（事件中转）+ PetPublisher（桌宠侧推送）的确定性测试。

两层要分开测：
    PetHub       —— 服务端状态机：最新快照、历史、过期、非法 status、订阅回调
    PetPublisher —— 桌宠侧：非阻塞、只留最新、服务端没起也不炸

不碰网络（除了最后一个"服务端没起"的用例，它故意打一个必然拒绝的端口）。
"""

from __future__ import annotations

import json
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from server.core.pet_hub import PetHub, STALE_S          # noqa: E402
from server.core.pet_listener import PetEvent           # noqa: E402
from server.core.pet_publish import PetPublisher        # noqa: E402

_fails: list[str] = []
_checks = 0


def check(cond: bool, name: str) -> bool:
    global _checks
    _checks += 1
    if not cond:
        _fails.append(name)
        print(f"  [FAIL] {name}")
    return bool(cond)


def ev(status: str, msg: str, level: str = "info", **bev) -> dict:
    return PetEvent(status=status, message=msg, message_level=level,
                    evidence=bev, ts=time.time()).to_dict()


# ---------------------------------------------------------------- PetHub
def test_hub_basic() -> None:
    print("PetHub：最新 / 历史 / 订阅")
    h = PetHub()
    check(h.snapshot()["status"] == "idle", "空 hub 的 status 是 idle")
    check(h.snapshot()["message"] == "还没听到声音", "空 hub 有话术兜底")
    check(h.snapshot()["age_s"] is None, "空 hub 没有 age_s")

    h.update(ev("listening", "在听"))
    h.update(ev("alert", "疑似诈骗", "danger", scam_level="danger"))
    snap = h.snapshot()
    check(snap["status"] == "alert", "快照是最新一条")
    check(snap["message"] == "疑似诈骗", "message 跟着最新走")
    check(len(h.history()) == 2, "历史有两条")
    check(h.history()[-1]["status"] == "alert", "历史按时间升序、最后一条最新")

    got: list[str] = []
    h.on_update(lambda e: got.append(e["status"]))
    h.update(ev("thinking", "在判"))
    check(got == ["thinking"], "订阅回调收到新事件")

    h.reset()
    check(h.snapshot()["status"] == "idle" and not h.history(), "reset 清空")


def test_hub_invalid() -> None:
    print("PetHub：非法与边界")
    h = PetHub()
    h.update(ev("listening", "ok"))
    h.update(ev("booo", "瞎写的状态"))
    snap = h.snapshot()
    check(snap["status"] == "idle", "非法 status 退回 idle")
    # 非法事件**仍进历史**（历史是排查用的，写错了更该留痕），但状态被改成 idle
    check(len(h.history()) == 2, "非法一条也进历史（留痕）")
    check(h.history()[-1]["status"] == "idle", "历史里那条已被改成 idle")
    check("booo" in snap.get("reason", ""), "reason 记下非法值")
    check(h.update({"message": "只给 message"})["status"] == "idle", "缺 status 也退回 idle")

    bad_cb = h.on_update(lambda e: 1 / 0)
    h.update(ev("idle", "x"))   # 回调抛异常不能影响 update
    check(h.snapshot()["status"] == "idle", "订阅回调抛异常不影响 update")
    check(bad_cb is None, "on_update 无返回值")

    check(len(PetHub(history=2).history()) == 0, "history 参数可设（空表）")


def test_hub_stale() -> None:
    print("PetHub：过期")
    h = PetHub()
    h.update(ev("alert", "刚才是诈骗"))
    fresh = h.snapshot()
    check(fresh["stale"] is False, "刚更新过不算过期")

    # 直接改内部时间，模拟"30 多秒没新事件"
    h._at -= STALE_S + 1
    old = h.snapshot()
    check(old["stale"] is True, "超过 STALE_S 标记过期")
    check(old["status"] == "idle", "过期后 status 回落 idle")
    check("暂时没在听" in old["message"], "过期后 message 是兜底话术")
    check(len(h.history()) == 1, "过期不影响历史")
    check(h.snapshot(now=h._at)["stale"] is False, "传 now 可显式判新鲜度")


# ----------------------------------------------------------- PetPublisher
def test_publisher_queue() -> None:
    print("PetPublisher：非阻塞与只留最新")
    p = PetPublisher("http://127.0.0.1:9", timeout=0.2)   # 不 start，只测队列行为
    check(p.publish(ev("listening", "第一条")) is True, "第一条进队成功")
    t0 = time.monotonic()
    r2 = p.publish(ev("alert", "第二条"))
    dt = time.monotonic() - t0
    check(r2 is False, "第二条顶掉第一条（返回 False）")
    check(p.dropped == 1, "dropped 计数 +1")
    check(dt < 0.05, f"publish 非阻塞（{dt * 1000:.1f}ms）")
    check(p.stats()["sent"] == 0, "没 start 就不会有人发")

    ok = p.publish({"status": "idle", "message": "dict 也行"})
    check(isinstance(ok, bool), "传 dict 也接受")

    class Bad:
        def to_dict(self):
            raise RuntimeError("坏对象")

    check(p.publish(Bad()) is False, "拿不到 dict 时返回 False 且不抛")


def test_publisher_offline() -> None:
    print("PetPublisher：服务端没起也不炸")
    p = PetPublisher("http://127.0.0.1:9", timeout=0.2).start()
    try:
        p.publish(ev("alert", "没人收"))
        for _ in range(50):
            if p.failed or p.sent:
                break
            time.sleep(0.02)
        check(p.failed >= 1, "连接被拒 → failed 计数")
        check(p.sent == 0, "没有误报成功")
        check(bool(p.last_error), "last_error 有内容")
    finally:
        p.close()
        for _ in range(30):
            if not p._t.is_alive():
                break
            time.sleep(0.02)
        check(not p._t.is_alive(), "close() 能停掉后台线程")


def test_publisher_real_post() -> None:
    print("PetPublisher：真的 POST 到本地 stub")
    import http.server
    import threading

    got: list[dict] = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            n = int(self.headers.get("Content-Length", 0))
            got.append(json.loads(self.rfile.read(n) or b"{}"))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"ok":true}')

        def log_message(self, *a):  # noqa: D102
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    p = PetPublisher(f"http://127.0.0.1:{port}", timeout=1.0).start()
    try:
        p.publish(ev("alert", "这条要真的发出去", "danger", scam_level="danger"))
        for _ in range(80):
            if got:
                break
            time.sleep(0.02)
        check(len(got) == 1, "stub 收到一条")
        check(got and got[0]["status"] == "alert", "status 原样送达")
        check(got and got[0]["message"] == "这条要真的发出去", "中文 message 没乱码")
        check(p.sent == 1 and p.failed == 0, "sent 计数正确")
    finally:
        p.close()
        srv.shutdown()


def test_hub_meeting_passthrough():
    """`meeting` 是新增顶层字段，必须原样透传（2号 2026-12-09 10:25 · G3）。

    形状固定 `{active, app, title, since_s, source}`；它是**字段不是状态**，
    所以既不进六态枚举，也不该被 update() 拦、被 snapshot() 改。
    """
    hub = PetHub()
    mt = {"active": True, "app": "wemeeting", "title": "腾讯会议 - 项目沟通",
          "since_s": 12.4, "source": "process"}
    rec = hub.update({"status": "listening", "message": "腾讯会议 · 已监听",
                      "message_level": "info", "meeting": mt})
    check(rec.get("meeting") == mt, "update() 原样保留 meeting")
    snap = hub.snapshot()
    check(snap.get("meeting") == mt, "snapshot() 能看到 meeting")
    check(snap["status"] == "listening", "六态枚举不受 meeting 影响")

    hub.update({"status": "idle", "meeting": {"active": False, "app": "", "since_s": 0, "source": ""}})
    check(hub.snapshot().get("meeting", {}).get("active") is False, "active=false 也原样保留（不删字段）")

    # 旧版桌宠不带这个字段：不能凭空塞一个假的会议状态
    hub.update({"status": "idle", "message": "普通事件"})
    check("meeting" not in hub.snapshot(), "没有 meeting 的旧事件不补字段")


def test_hub_snapshot_never_throws():
    """上游 20091 挂了、事件字段歪了，snapshot() 都不许抛（2号 10:25 交付物 3）。

    `/api/pet/state` 是前端 5 秒轮询的那个口：它抛一次，页面就白屏一次。
    """
    hub = PetHub()
    weird = [{"status": None}, {"status": "alert", "message": None},
             {"status": "alert", "meeting": "not-a-dict"},
             {"status": 123, "message_level": "DANGER"}, {}]
    for ev in weird:
        try:
            hub.update(ev)
            snap = hub.snapshot()
            check(isinstance(snap, dict) and "status" in snap, f"snapshot 可用：{ev}")
            check(snap["message_level"] in ("info", "warn", "danger"),
                  f"message_level 三档兜住：{ev}")
        except Exception as exc:  # noqa: BLE001
            check(False, f"snapshot() 抛异常（{ev}）: {exc}")


def test_hub_history_for_export():
    """历史回看「导出 txt」的前提（主人 2026-12-13 派）。

    导出文件里有两节要靠这里：
      ① 触发警告的那句话 —— 需要 `asr_text`（ASR 原文）随事件存进历史，不能只在最新快照里；
      ② 逐条识别结果 —— 需要历史条数与真实存下来的条数一致。
    缓存是环形的：满了就挤掉最老的，所以必须能把「挤掉了多少条」说出口，
    否则导出页写「共 N 条」其实只是「只剩 N 条」。
    """
    print("PetHub：导出历史的前提（ASR 原文 / 条数 / 丢弃计数）")
    from server.core.pet_hub import HISTORY
    hub = PetHub()
    check(HISTORY >= 200, f"默认缓存够导出一次取的 200 条（现 {HISTORY}）")
    check(hub.history_cap == HISTORY, "history_cap 报的就是缓存上限")
    check(hub.history_dropped == 0, "新 hub 没丢过数据")

    rec = hub.update({"status": "alert", "message": "这段声音像是合成的", "message_level": "danger",
                      "asr_text": "你把验证码报给我一下",
                      "evidence": {"voice_p": 0.9988}})
    stored = hub.history()[-1]
    check(stored.get("asr_text") == "你把验证码报给我一下", "ASR 原文进历史（导出第①节靠它）")
    check(stored.get("message") == "这段声音像是合成的", "结论文案进历史")
    check((stored.get("evidence") or {}).get("voice_p") == 0.9988, "证据分数进历史（导出要写 p=）")
    check(stored is rec or stored.get("received_at") == rec.get("received_at"), "历史里就是刚存的那条")

    # 塞满 + 多塞 5 条：能报出被挤掉的 5 条
    small = PetHub(history=3)
    for i in range(3):
        small.update(ev("listening", f"在听 {i}"))
    check(small.history_dropped == 0, "刚好塞满不算丢")
    for i in range(5):
        small.update(ev("listening", f"超额 {i}"))
    check(small.history_dropped == 5, f"超额 5 条就记 5（实 {small.history_dropped}）")
    check(len(small.history()) == 3, "存的条数还是上限")
    check(small.snapshot()["history_dropped"] == 5, "snapshot 里带 history_dropped")
    check(small.history()[-1]["message"] == "超额 4", "留下的是最新的")
    small.reset()
    check(small.history_dropped == 0 and not small.history(), "reset 把丢弃计数也清掉")

    # n 比缓存大时不能报错，也不能凭空补
    check(len(hub.history(999)) == len(hub.history()), "n 超上限时按现有条数返回")


def main() -> int:
    for fn in (test_hub_basic, test_hub_invalid, test_hub_stale,
               test_publisher_queue, test_publisher_offline, test_publisher_real_post,
               test_hub_meeting_passthrough, test_hub_snapshot_never_throws,
               test_hub_history_for_export):
        fn()
    print()
    if _fails:
        print(f"❌ {len(_fails)}/{_checks} 失败：{_fails}")
        return 1
    print(f"全部 {_checks} 项通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
