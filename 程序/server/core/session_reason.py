"""会话"为什么没结论"的单值原因 + 计数（2026-12-09 17:45）。

为什么单独一个模块：同一个值有两处消费者——
  * `server/api/main.py::_session_reason` → `/api/sessions` 的 live 行；
  * `server/core/session.py::_fused_snapshot` → `/ws/view` 的 `fused.reason`（2号 17:15 的 L3）。
页面是只读订阅 `fused` 的，拿不到 `/api/sessions`，所以两边必须是**同一套判据**，
否则页面那句「为什么没结论」会跟接口对不上。放在这里也顺手绕开 `session → main` 的循环导入。

判据按"先卡在哪一步"排序，第一个命中即返回：

    no_frames          一帧都没进来（采集没开始 / 窗口选错）
    face_too_small     人脸框过半小于闸门（远景、屏幕上的人太小）
    no_face            补丁里确实没脸（本地判头闸门，或上游 2102 占多数）
    degraded           画面被量成重度压缩/磨皮，证据不可信（grade>=2 过半数）
    upstream_timeout   复核没拿到分数，且超时占无效票多数
    no_result          复核拿到票但没结论（其它原因）
    too_few_frames     结论票不足 3 张（刚开会话、刚切窗口）
    recheck_failed     复核跑够 3 轮一张票都没拿到（引擎不可用）
    ok                 其余

几个容易读错的地方：

* **`no_result` 是"没拿到结论"，不是"没检测到脸"。** 2号 16:15 的表把它叫
  `no_face`，页面文案叫 `no_result`，是同一件事；真正"补丁里没脸"是 `patch_no_face`。
* **`patch_no_face` 要分母。** 只看 `gen_gate_noface > 0` 会把开场那一两次抖动
  报成"整场都没脸"，所以要求 `gen_calls >= 3` 且占比 > 0.5。
* **`recheck_failed` 要求 `runs >= 3`。** 刚建会话 1 秒内 `runs=0`，不该被说成
  "引擎不可用"。
* 所有值都 fail-soft：字段缺失、类型不对一律按 0 / 空 dict 处理——这段是给人看的
  说明文字，不能因为一个脏字段把打分回包带崩。
"""

from __future__ import annotations

#: 框错位判据（5号 2026-12-09 18:44 要一个能进抽屉的字段）。
#: 与 `out/_watch_metrics.py` 的盯盘闸门同一套阈值：样本太少不判，
#: 因为开场两票就喊"框错位"比不喊更糟。
MISALIGN_MIN_INVALID = 5
MISALIGN_RATIO = 0.5

#: 画面被量成重度压缩/磨皮的帧占比超过这个数，且复核确实拿到过票（ok>=3），
#: 才把"没结论"归因到画质。2号 19:15 那场的 heavy_ratio 是 0.958。
DEGRADED_HEAVY = 0.8
#: 无效票里超时占到这个比例，就把原因判成 `upstream_timeout`（而不是笼统的 no_result）。
TIMEOUT_RATIO = 0.5

#: 对外暴露的七个取值（页面按这个集合写文案，增删都要两边同步）
#: 2026-12-12 19:15（2号 第六轮）：`patch_no_face` 拆成 `no_face` / `degraded` /
#: `upstream_timeout` 三条——用户看到「证据不足」时，处置动作完全不同：
#: 磨皮是「换个清晰画面/别用强降噪素材」，没脸是「把脸摆正或换窗口」，
#: 超时是「等下一轮，不用动」。旧值 `patch_no_face` 保留为兼容别名，
#: 页面若还认它就当 `no_face` 处理；新代码不再产出它。
REASONS = (
    "no_frames",
    "face_too_small",
    "no_face",
    "degraded",
    "upstream_timeout",
    "no_result",
    "too_few_frames",
    "recheck_failed",
    "ok",
)


def _int(v) -> int:
    """把任意快照字段读成非负整数（`None`/字符串/NaN 都当 0）。"""
    try:
        n = int(v)
    except (TypeError, ValueError):
        return 0
    return n if n > 0 else 0


def _ratio(part: int, whole: int) -> float:
    return part / whole if whole > 0 else 0.0


def _float(v) -> float:
    """把任意快照字段读成浮点（None / 空串 / NaN 都当 0.0）。"""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return 0.0
    return f if f == f else 0.0


def is_frame_misalign(snap: dict) -> bool:
    """上游 2102 一片、但本地判头说补丁里有脸 ⇒ 框和上传帧坐标系不一致。

    两种"没脸"要分开给用户看（5号 18:44）：
      * `no_face_2102` 高、本地判头也说没脸 → 窗口里真没人，提示摆正/换窗口；
      * `no_face_2102` 高、本地判头却"补丁里有脸" → 我们自己的框错了（BUG-7）。

    `invalid` 用复核器的无效票数当分母（2102 + 超时 + 契约错都算无效），
    所以这条只在"无效票里大半是没脸"时才成立，超时多的场次不会被误判。
    """
    if not isinstance(snap, dict):
        return False
    rc = snap.get("recheck")
    rc = rc if isinstance(rc, dict) else {}
    invalid = _int(rc.get("invalid"))
    if invalid < MISALIGN_MIN_INVALID:
        return False
    no_face = _int(rc.get("no_face_2102"))
    if no_face / invalid <= MISALIGN_RATIO:
        return False
    # 本地判头自己也说"补丁里没脸"时，这不是坐标系问题，是画面里真没人。
    return _int(snap.get("gen_gate_noface")) == 0


def reason_of(snap: dict) -> str:
    """给一份会话快照（`Session.summary()` 或 `_public_session()` 的形状）：返回单值原因。"""
    if not isinstance(snap, dict):
        return "no_frames"

    frames = _int(snap.get("face_frames"))
    if frames <= 0:
        return "no_frames"

    if _ratio(_int(snap.get("small_face_frames")), frames) > 0.5:
        return "face_too_small"

    rc = snap.get("recheck")
    rc = rc if isinstance(rc, dict) else {}
    invalid = _int(rc.get("invalid"))
    no_face_2102 = _int(rc.get("no_face_2102"))

    # 先判画质：上游照样给过票（ok>=3），说明补丁里那块脸是存在的，只是被
    # 强磨皮/降噪抹平了。这一条要排在 `no_face` 之前，否则现场那场
    # （heavy_ratio 0.958、判头偶然几批没检出脸）会被说成"没人脸"，
    # 用户按提示去摆正脸，怎么摆都没用。
    # level 只认还没出结论的场次（"" / grey），已经报警的不要被说成"证据不足"。
    if (_float(snap.get("heavy_ratio")) >= DEGRADED_HEAVY
            and _int(rc.get("ok")) >= 3
            and str(snap.get("level") or "") in ("", "grey")):
        return "degraded"

    gen_calls = _int(snap.get("gen_calls"))
    noface = _int(snap.get("gen_gate_noface"))
    if gen_calls >= 3 and _ratio(noface, gen_calls) > 0.5:
        return "no_face"
    # 本地闸门没检出脸、上游 2102 又占无效票多数 —— 两边都说没脸，就是真没脸。
    if invalid >= 3 and _ratio(no_face_2102, invalid) > 0.5 and noface > 0:
        return "no_face"

    done = _int(snap.get("faces_done"))
    to = _int(rc.get("upstream_timeout"))
    if to >= 3 and _ratio(to, max(invalid, 1)) >= TIMEOUT_RATIO:
        return "upstream_timeout"
    if done > 0 and _ratio(_int(snap.get("faces_no_result")), done) > 0.5:
        return "no_result"

    if done < 3:
        return "too_few_frames"

    if _int(rc.get("runs")) >= 3 and _int(rc.get("ok")) == 0:
        return "recheck_failed"

    return "ok"


def counters_of(snap: dict) -> dict:
    """页面要能截图的五个计数（2号 17:15 给四个，4号 17:34 补第五个）。

    `no_result` 用**票数**（`faces_no_result`）而不是比例：现场拍照时 53 这个数字
    比 0.53 好解释，而且和 `face_frames` 摆在一起能立刻看出"票都白投了"。
    `no_face_upstream` 是上游 2102「未检测到人脸」的次数，来自复核器计数
    （`RecheckStats.no_face_2102`，判据与 `recheck_dump.is_face_miss` 同源）；
    它和 `patch_noface` 是两回事：前者是**上游**在补丁里找不到脸，后者是**我们**
    判定头自检时找不到脸。两者都大涨才说明框选错了。

    `silent_skips`（2026-12-09 19:40，2号 选 A 的第 2 条理由）：这一路有多少次音频
    窗口因为"安静"被跳过。它是**会话量**——`make_audio_rechecker()` 每会话建一个复核器，
    计数不跨会话累计。静音不算失败，这个数字不是错误计数；它的用途是让"没听见人说话"
    在页面上有据可查（否则用户只看到 `error`，会以为引擎坏了）。
    """
    if not isinstance(snap, dict):
        snap = {}
    rc = snap.get("recheck")
    rc = rc if isinstance(rc, dict) else {}
    ar = snap.get("audio_recheck")
    ar = ar if isinstance(ar, dict) else {}
    return {
        "face_frames": _int(snap.get("face_frames")),
        "no_result": _int(snap.get("faces_no_result")),
        "too_small": _int(snap.get("small_face_frames")),
        "patch_noface": _int(snap.get("gen_gate_noface")),
        "no_face_upstream": _int(rc.get("no_face_2102")),
        "silent_skips": _int(ar.get("silent_skips")),
        # 2026-12-12 19:15（2号）：把"没结论"拆开之后，页面和抽屉都要能看到
        # 这两类各自的分母，否则文案说"画面被你磨平了"却没有数字支撑。
        "degraded": _int(rc.get("degraded_rounds")),
        "upstream_timeout": _int(rc.get("upstream_timeout")),
        # 2026-12-13（2号）：A 路径的可见面。`silent_skips` 说的是"静音被跳过"，
        # `audio_direct` 说的是"这句真的送上去直判了"——一个是没送，一个是送了，
        # 放在一起才能解释"为什么这一场没有音频结论"。
        "audio_direct": _int(ar.get("direct_runs")),
    }
