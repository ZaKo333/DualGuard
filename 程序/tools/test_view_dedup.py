"""`/ws/view` 去重过滤器的单测（不需要起服务）。

覆盖：
1. 内容完全相同（只有 seq/t/latency 变）→ 不重发
2. 分数变 0.01 → 重发
3. 逼近最小间隔 → 压住；间隔够了 → 放出最新
4. 内容不变但过保活期 → 重发（并记 keepalive）
5. 新会话首条 → 直接发
6. touch() 之后不会立刻重发（新面板补发那一条的语义）
7. forget() 之后当成新会话
8. stats 的 ratio 口径
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.core.viewfilter import KEEPALIVE_S, MIN_INTERVAL_S, ViewFilter, signature  # noqa: E402

PASS = FAIL = 0


def ck(name: str, cond: bool) -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [OK] {name}")
    else:
        FAIL += 1
        print(f"  [XX] {name}")


def msg(p: float = 0.31, level: str = "low", seq: int = 1, lat: int = 12) -> dict:
    return {
        "seq": seq, "t": 100 + seq, "latency_ms": lat, "model": "recheck",
        "face": {"p_fake": p, "backend": "recheck"},
        "audio": {"p_fake": None, "used": False},
        "fused": {"p": p, "level": level, "hits": 0},
    }


def main() -> int:
    print("viewfilter 单测")
    print("-" * 60)

    print("1. 只有 seq/t/latency 变化 → 不重发")
    f = ViewFilter()
    ck("首条发送", f.should_send("s1", msg(seq=1, lat=10), 0.0) is True)
    ck("次条被压（0.1s 内）", f.should_send("s1", msg(seq=2, lat=99), 0.1) is False)
    ck("1s 后仍被压（内容相同）", f.should_send("s1", msg(seq=3, lat=50), 1.0) is False)

    print("2. 分数变 0.01 → 重发")
    ck("p 0.31 → 0.32", f.should_send("s1", msg(p=0.32, seq=4), 1.1) is True)

    print("3. 最小间隔")
    g = ViewFilter()
    g.should_send("s2", msg(p=0.10), 0.0)
    ck("间隔内变化被压", g.should_send("s2", msg(p=0.50), MIN_INTERVAL_S / 2) is False)
    ck("间隔够了放开", g.should_send("s2", msg(p=0.50), MIN_INTERVAL_S + 0.01) is True)

    print("4. 保活")
    h = ViewFilter()
    h.should_send("s3", msg(p=0.20), 0.0)
    ck("1s 内不重发", h.should_send("s3", msg(p=0.20), 1.0) is False)
    ck("过保活期重发", h.should_send("s3", msg(p=0.20), KEEPALIVE_S + 0.1) is True)
    ck("keepalive 计数 = 1", h.stats()["keepalive"] == 1)

    print("5. 新会话首条")
    i = ViewFilter()
    i.should_send("a", msg(), 0.0)
    ck("另一个 sid 首条发送", i.should_send("b", msg(), 0.0) is True)

    print("6. touch 语义（新面板补发那条）")
    j = ViewFilter()
    j.touch("s4", msg(p=0.40), 0.0)
    ck("touch 后立刻广播被压", j.should_send("s4", msg(p=0.40), 0.05) is False)
    ck("touch 后内容变了照发", j.should_send("s4", msg(p=0.41), 0.30) is True)

    print("7. forget")
    k = ViewFilter()
    k.should_send("s5", msg(p=0.66), 0.0)
    k.forget("s5")
    ck("forget 后当新会话", k.should_send("s5", msg(p=0.66), 0.01) is True)

    print("8. 签名与统计")
    a = signature(msg(seq=1, lat=5))
    b = signature(msg(seq=99, lat=999))
    c = signature(msg(p=0.90))
    ck("seq/latency 不进签名", a == b)
    ck("分数进签名", a != c)
    ck("ratio 在 0~1", 0.0 <= k.stats()["ratio"] <= 1.0)

    print("-" * 60)
    print(f"通过 {PASS} / 失败 {FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
