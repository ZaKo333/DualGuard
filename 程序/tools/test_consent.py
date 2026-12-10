"""隐私授权弹窗与同意记录的回归测试。

跑法：`python tools/test_consent.py`（退出码 0 = 全 PASS）

为什么要测这个：同意是法律意义上的动作，不是装饰。这里覆盖的是"哪种情况下会
误判成已同意"——版本变更、文件损坏、被手动删掉、弹窗没勾选就能点同意。
任何一条走错，程序就会在用户不知情的时候把音视频传出去。
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from client import consent  # noqa: E402
from client.ui import ConsentDialog, _consent_text, _mic_consent_text  # noqa: E402
_consent_mic = consent  # 同一个模块，别名只为让"麦克风那节"读起来独立

results: list[tuple[bool, str]] = []


def check(ok: bool, name: str, detail: str = "") -> None:
    results.append((bool(ok), f"{name}{(' — ' + detail) if detail else ''}"))


def _isolate() -> str:
    """每个用例换一个全新的 LOCALAPPDATA，互不污染。"""
    tmp = tempfile.mkdtemp(prefix="sy_mic_")
    os.environ["LOCALAPPDATA"] = tmp
    return tmp


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv[:1])  # noqa: F841
    tmp = tempfile.mkdtemp(prefix="sy_consent_")
    os.environ["LOCALAPPDATA"] = tmp  # consent 每次调用都读环境变量，这里能生效

    # 1) 干净环境：没同意过
    check(not consent.is_accepted(), "干净环境未同意", f"path={consent.consent_path()}")
    check(not consent.consent_path().exists(), "干净环境没有记录文件")

    # 2) 记录同意
    p = consent.save_accepted({"server": "ws://test"})
    check(p.exists(), "同意后记录文件已写入")
    check(consent.is_accepted(), "同意后 is_accepted 为真")
    check(bool(consent.accepted_at()), "记录了同意时间", consent.accepted_at())

    # 3) 版本变化必须重新同意（上传内容变了，旧同意不成立）
    check(not consent.is_accepted("2"), "版本不同视为未同意")

    # 4) 只读弹窗：已同意时显示已授权且不可改
    dlg = ConsentDialog(None, "ws://test", read_only=True)
    check(dlg.chk.isChecked() and not dlg.chk.isEnabled(), "只读弹窗显示已授权")
    dlg.close()

    # 5) 撤回
    check(consent.revoke(), "撤回返回 True")
    check(not consent.is_accepted(), "撤回后未同意")
    check(consent.revoke() is False, "重复撤回返回 False（不报错）")

    # 6) 文件损坏不能当已同意
    consent.consent_path().parent.mkdir(parents=True, exist_ok=True)
    consent.consent_path().write_text("{坏掉的 json", encoding="utf-8")
    check(not consent.is_accepted(), "文件损坏视为未同意")

    # 7) 授权弹窗：不勾选不能同意
    auth = ConsentDialog(None, "ws://test", read_only=False)
    check(not auth.btn_ok.isEnabled(), "未勾选时同意按钮禁用")
    check("请先勾选" in auth.btn_ok.text(), "未勾选时按钮文案提示先勾选", auth.btn_ok.text())
    auth.chk.setChecked(True)
    check(auth.btn_ok.isEnabled(), "勾选后同意按钮可用")
    check(auth.btn_ok.text() == "同意并继续", "勾选后按钮文案变为同意", auth.btn_ok.text())
    auth.chk.setChecked(False)
    check(not auth.btn_ok.isEnabled(), "取消勾选后重新禁用")
    auth.chk.setChecked(True)
    auth.btn_ok.click()  # 模拟点"同意并继续"
    check(auth.result() == int(auth.DialogCode.Accepted), "点同意返回 Accepted")
    auth.close()

    # 8) wss 与 ws 的文案必须不同（明文这件事必须写出来）
    check("明文" in _consent_text("ws://1.2.3.4/ws"), "ws 文案提示明文传输")
    check("TLS" in _consent_text("wss://a/ws"), "wss 文案提示 TLS")
    check(consent.accepted_at() == "", "撤回/损坏后不再报告同意时间")

    # 9) 麦克风授权是独立的另一套：键不同、版本不同、撤回只撤自己
    mic_ok = _isolate()
    check(not _consent_mic.is_mic_accepted(), "干净环境未授权麦克风")
    _consent_mic.save_mic_accepted({"via": "test"})
    check(_consent_mic.is_mic_accepted(), "记录后麦克风授权生效")
    check(not _consent_mic.is_accepted(), "麦克风授权不等于上传授权")
    check(not _consent_mic.is_mic_accepted("2"), "麦克风版本变更后失效")
    _consent_mic.save_mic_accepted({"via": "test"})
    _consent_mic.revoke_mic()
    check(not _consent_mic.is_mic_accepted(), "撤回麦克风后失效")
    check(not _consent_mic.revoke_mic(), "重复撤回麦克风返回 False")

    # 10) 上传授权与麦克风授权互不影响
    _isolate()
    _consent_mic.save_accepted({"server": "ws://127.0.0.1:8000/ws/session"})
    _consent_mic.save_mic_accepted()
    check(_consent_mic.is_accepted() and _consent_mic.is_mic_accepted(), "两套授权可并存")
    _consent_mic.revoke_mic()
    check(_consent_mic.is_accepted() and not _consent_mic.is_mic_accepted(),
          "撤麦克风不动上传授权")
    _consent_mic.save_mic_accepted()
    _consent_mic.revoke()
    check(not _consent_mic.is_accepted() and not _consent_mic.is_mic_accepted(),
          "revoke() 是全部撤回（两套一起失效）")

    # 11) 文件损坏/被改坏时，麦克风按未授权处理
    _isolate()
    path = _consent_mic.consent_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{ not json", encoding="utf-8")
    check(not _consent_mic.is_mic_accepted(), "文件损坏视为未授权麦克风")
    path.write_text('{"mic": {"accepted": true}}', encoding="utf-8")
    check(not _consent_mic.is_mic_accepted(), "缺版本号视为未授权麦克风")

    # 12) 文案四要素（2号 2026-12-06 定的：本机转写 / 不出机器 / 一键关 / 改版重问）
    txt = _mic_consent_text()
    for kw, name in [
        ("不离开这台电脑", "文案写明音频不出机器"),
        ("本机", "文案写明本机转写"),
        ("暂停监听", "文案写明一键停采"),
        ("重新问你", "文案写明改版重问"),
        ("不上传", "文案写明不上传"),
        ("127.0.0.1", "文案写明本机服务端这一例外"),
    ]:
        check(kw in txt, name)

    width = max(len(n) for _, n in results)
    for ok, name in results:
        print(f"[{'PASS' if ok else 'FAIL'}] {name}")
    bad = [n for ok, n in results if not ok]
    print(f"\n{len(results) - len(bad)}/{len(results)} PASS" + ("" if not bad else f"，失败：{bad}"))
    _ = width
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
