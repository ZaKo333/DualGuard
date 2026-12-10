"""音频回环设备选择 —— 一处选对，处处选对。

为什么单独抽出来：整机 loopback 有多个候选（Steam 虚拟声卡、Realtek、HDMI 显示器……），
`soundcard.all_microphones(include_loopback=True)[0]` 拿到的往往不是当前真正在出声的那个设备，
结果就是录到一条 -180 dBFS 的全静音流，还很难察觉（帧照样在传，只是没声音）。

规则：默认扬声器名与 loopback 设备名在同一台机器上是一致的（同一个端点），
所以优先精确匹配 default_speaker().name；匹配不上再退回名字相似度，最后才取第一个。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class DevicePick:
    device: object | None
    name: str = ""
    note: str = ""


def list_loopbacks() -> list:
    import soundcard as sc

    return [m for m in sc.all_microphones(include_loopback=True) if getattr(m, "isloopback", False)]


def list_speakers() -> list:
    import soundcard as sc

    return list(sc.all_speakers())


def pick_loopback(hint: str = "") -> DevicePick:
    """返回应当录音的回环设备。hint 为设备名片段（用户手动指定时）。"""
    import soundcard as sc

    cands = list_loopbacks()
    if not cands:
        return DevicePick(None, note="没有 loopback 设备（系统缺少可录的输出端点）")

    if hint:
        hit = [m for m in cands if hint.lower() in m.name.lower()]
        if hit:
            return DevicePick(hit[0], hit[0].name, f"按名称片段 '{hint}' 指定")
        return DevicePick(cands[0], cands[0].name, f"未找到名称含 '{hint}' 的设备，退回 {cands[0].name}")

    try:
        spk = sc.default_speaker()
    except Exception:  # noqa: BLE001
        spk = None
    if spk is not None:
        exact = [m for m in cands if m.name == spk.name]
        if exact:
            return DevicePick(exact[0], exact[0].name, "匹配默认扬声器")
        # 名字不完全一致时用前缀近似（如 "扬声器 (2- Realtek)" vs "2- Realtek"）
        key = spk.name.split("(")[-1].split(")")[0].strip().lower() or spk.name.lower()
        near = [m for m in cands if key and key in m.name.lower()]
        if near:
            return DevicePick(near[0], near[0].name, f"近似匹配默认扬声器({spk.name})")

    return DevicePick(cands[0], cands[0].name, f"未匹配到默认扬声器，退回 {cands[0].name}")


def describe() -> str:
    """给人看的设备清单，客户端 UI 的"音频源"下拉框直接用这个顺序。"""
    lines = []
    try:
        import soundcard as sc

        spk = sc.default_speaker()
        lines.append(f"默认扬声器: {spk.name}")
    except Exception as e:  # noqa: BLE001
        lines.append(f"默认扬声器: 取不到（{type(e).__name__}）")
    lines.append("回环设备:")
    for i, m in enumerate(list_loopbacks()):
        lines.append(f"  [{i}] {m.name}")
    return "\n".join(lines)


if __name__ == "__main__":
    print(describe())
    p = pick_loopback()
    print(f"选中: {p.name}  ({p.note})")
