# -*- coding: utf-8 -*-
"""把 configs/pet_kb.yaml 编译成 data/kb.json（/api/kb 的数据源）。

为什么要有这一步：2号 2026-12-08 16:20 定的是 `素材与源码\\data\\kb.json`；
但手写 JSON 的转义容易出错，人写 YAML 更舒服（引号、多行都不用管）。
所以 YAML 是**编辑格式**，JSON 是**发布格式**——改完文案跑一次本脚本即可。

    python tools/build_kb_json.py            # 生成/覆盖 data/kb.json
    python tools/build_kb_json.py --check    # 只校验：JSON 是否落后于 YAML

标签（tags）来源：条目上的 `tags` 字段优先；没有就用 related_rules 往下映射
（R5 → ai_face / voice_clone，R1 → public_security …），这样老条目也不会没标签。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
YAML_PATH = ROOT / "configs" / "pet_kb.yaml"
JSON_PATH = ROOT / "data" / "kb.json"

RULE_TAGS = {
    "R1": ["public_security"],
    "R2": ["customer_service"],
    "R3": ["part_time_job"],
    "R4": ["investment"],
    "R5": ["ai_face", "voice_clone"],
    "R6": ["code"],
    "R7": ["rebate"],
}


def _tags_of(entry: dict) -> list[str]:
    # 显式 tags 优先且**不再展开 related_rules**：否则 R5 会把"AI 换脸"也打上
    # voice_clone，页面上按"克隆声音"筛出来的条目就混进了换脸。
    explicit = [str(t).strip() for t in (entry.get("tags") or []) if str(t).strip()]
    if explicit:
        return list(dict.fromkeys(explicit))
    tags: list[str] = []
    for r in entry.get("related_rules") or []:
        tags.extend(RULE_TAGS.get(str(r).upper(), []))
    return list(dict.fromkeys(tags))


def _body_of(entry: dict) -> str:
    parts = [str(entry.get("one_line") or "").strip()]
    flags = entry.get("red_flags") or []
    if flags:
        parts.append("听到这些要停一下：\n" + "\n".join(f"· {f}" for f in flags))
    steps = entry.get("verify_steps") or []
    if steps:
        parts.append("怎么自己核实：\n" + "\n".join(f"{i}. {s}" for i, s in enumerate(steps, 1)))
    if entry.get("what_to_do"):
        parts.append(f"已经说漏/转过了：{entry['what_to_do']}")
    return "\n\n".join(p for p in parts if p)


def build() -> dict:
    data = yaml.safe_load(YAML_PATH.read_text(encoding="utf-8")) or {}
    items = []
    for e in data.get("entries") or []:
        items.append({
            "id": e["id"],
            "title": e.get("title", ""),
            "tags": _tags_of(e),
            "body": _body_of(e),
            "example": e.get("example", ""),
        })
    tz = timezone(timedelta(hours=8))
    return {"items": items,
            "updated_at": datetime.now(tz).isoformat(timespec="seconds"),
            "version": data.get("version", 1)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="只检查 JSON 是否落后于 YAML")
    args = ap.parse_args()

    if not YAML_PATH.is_file():
        print(f"[FAIL] 找不到 {YAML_PATH}")
        return 2

    payload = build()
    if args.check:
        if not JSON_PATH.is_file():
            print(f"[FAIL] 还没有 {JSON_PATH}，先跑一次不带 --check 的")
            return 1
        cur = json.loads(JSON_PATH.read_text(encoding="utf-8"))
        cur_items = cur.get("items") or []
        if [i["id"] for i in cur_items] != [i["id"] for i in payload["items"]]:
            print("[FAIL] data/kb.json 的条目与 YAML 不一致，需要重新生成")
            return 1
        for a, b in zip(cur_items, payload["items"]):
            if (a.get("title"), a.get("tags"), a.get("body")) != (b["title"], b["tags"], b["body"]):
                print(f"[FAIL] 条目 {a['id']} 内容落后于 YAML")
                return 1
        print(f"[OK] data/kb.json 与 YAML 一致（{len(cur_items)} 条）")
        return 0

    JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
    JSON_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"[OK] 写出 {JSON_PATH}（{len(payload['items'])} 条，updated_at={payload['updated_at']}）")
    for it in payload["items"]:
        print(f"   {it['id']:<16} tags={it['tags']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
