"""声影鉴真 v2 · 服务端入口（M2 阶段：链路打通，不吹指标）。

    python -m uvicorn server.api.main:app --host 127.0.0.1 --port 8000
    （工作目录 = 程序/）

端点：
    GET  /healthz            存活探针（白名单，不需要令牌）
    GET  /api/model-info     各通道后端状态（人脸插件是否接得上、为什么没接上）
    GET  /api/sessions       当前/最近会话的链路统计
    WS   /ws/session         上行二进制帧 / 下行 JSON 分数
    WS   /ws/view            只读订阅：实时分数 + 会话开关（前端面板用）
    POST /api/liveness/challenge  发起活体挑战
    POST /api/liveness/segment    提交一段动作帧
    POST /api/liveness            结算
    GET  /api/liveness/status     查询挑战状态

除 /healthz 外的 /api/* 一律要令牌（Authorization: Bearer 或 X-API-Key）。
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import sys
import time
from collections import defaultdict, deque
from pathlib import Path

import yaml
from fastapi import Body, FastAPI, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from server.core.audio_recheck import (
    AudioRechecker,
    NullAudioRecheck,
    RemoteAudioRecheck,
)
from server.core.face import FaceChain, build_face_chain
from server.core.fusion import FusionConfig
from server.core.liveness import LivenessGate, NullLiveness, RemoteLiveness
from server.core.recheck import NullRecheck, Rechecker, RemoteRecheck
from server.core.session import Session
from server.core.session_reason import counters_of, is_frame_misalign, reason_of
from server.core.viewfilter import ViewFilter
from shared.protocol import PROTOCOL_VERSION, Frame, MsgType, score_message

if getattr(sys, "frozen", False):
    # 打包后（PyInstaller）：configs/ 与 secrets.bat 放 exe 同级目录，可编辑；
    # 静态网页在 sys._MEIPASS（只读）。
    ROOT = Path(sys.executable).resolve().parent
else:
    # 源码运行：ROOT = 程序/
    ROOT = Path(__file__).resolve().parents[2]
CFG_PATH = ROOT / "configs" / "server.yaml"


def _ensure_upstream_keys() -> None:
    """没走 svc_host 的场合（脚本/探针/桌宠单独起），把 secrets.bat 里的上游 key 读进环境。

    服务端正常启动时 `svc_host.py` 已经把 `secrets.bat` 的变量注入了，这里不会生效；
    但 `tools/probe_mic_asr.py`、`tools/mic_cue.py` 这类脚本自己 `make_*_rechecker()` 时
    环境是空的，上游会回 `403 缺少或错误的 X-API-Key`——排查时很像"上游没起"。
    """
    if os.environ.get("SHENYING_RECHECK_KEY") and os.environ.get("SHENYING_AUDIO_RECHECK_KEY"):
        return
    secrets = ROOT / "secrets.bat"
    if not secrets.exists():
        return
    try:
        text = secrets.read_text(encoding="gbk", errors="ignore")
    except OSError:
        return
    for m in re.finditer(r"set\s+\"?([A-Z0-9_]+_KEY)=([^\s\"]+)", text):
        os.environ.setdefault(m.group(1), m.group(2))


def load_cfg() -> dict:
    if CFG_PATH.exists():
        cfg = yaml.safe_load(CFG_PATH.read_text(encoding="utf-8")) or {}
    else:
        cfg = {}
    # 环境变量优先，方便容器/灰度切换而不改文件
    import os

    face = cfg.setdefault("face", {}) or {}
    if os.environ.get("SHENYING_FACE_BACKEND"):
        face["backend"] = os.environ["SHENYING_FACE_BACKEND"]
    if os.environ.get("SHENYING_FACE_PLUGIN"):
        face["plugin_module"] = os.environ["SHENYING_FACE_PLUGIN"]
    if os.environ.get("SHENYING_FACE_REMOTE"):
        face["remote_url"] = os.environ["SHENYING_FACE_REMOTE"]
    if os.environ.get("SHENYING_TOKEN"):
        cfg.setdefault("auth", {})["token"] = os.environ["SHENYING_TOKEN"]
    if os.environ.get("SHENYING_DEMO") == "1":
        cfg.setdefault("debug", {})["demo_scores"] = True
    rk = cfg.setdefault("recheck", {}) or {}
    if os.environ.get("SHENYING_RECHECK"):
        rk["enabled"] = os.environ["SHENYING_RECHECK"] not in ("0", "false", "False", "no")
    if os.environ.get("SHENYING_RECHECK_URL"):
        rk["url"] = os.environ["SHENYING_RECHECK_URL"]
    if os.environ.get("SHENYING_RECHECK_KEY"):
        rk["key"] = os.environ["SHENYING_RECHECK_KEY"]
    # 调参用：重模型在 CPU 上跑 8 帧要 6s 以上，演示时常常要把窗口/超时改小改大，
    # 每次都改 yaml 容易忘还原，留环境变量更安全
    for env_name, key, cast in (
        ("SHENYING_RECHECK_TIMEOUT_MS", "timeout_ms", float),
        ("SHENYING_RECHECK_INTERVAL", "interval_s", float),
        ("SHENYING_RECHECK_WINDOW", "window_frames", int),
        ("SHENYING_RECHECK_MIN_NEW", "min_new_frames", int),
    ):
        raw = os.environ.get(env_name)
        if raw:
            try:
                rk[key] = cast(raw)
            except ValueError:
                print(f"[startup] 忽略无法解析的 {env_name}={raw!r}")
    cfg["recheck"] = rk

    # 音频复核器：同一套环境变量覆盖（端口/密钥/节奏都可能随部署变）
    ak = cfg.setdefault("audio_recheck", {}) or {}
    if os.environ.get("SHENYING_AUDIO_RECHECK"):
        ak["enabled"] = os.environ["SHENYING_AUDIO_RECHECK"] not in ("0", "false", "False", "no")
    if os.environ.get("SHENYING_AUDIO_RECHECK_URL"):
        ak["url"] = os.environ["SHENYING_AUDIO_RECHECK_URL"]
    if os.environ.get("SHENYING_AUDIO_RECHECK_KEY"):
        ak["key"] = os.environ["SHENYING_AUDIO_RECHECK_KEY"]
    for env_name, key, cast in (
        ("SHENYING_AUDIO_RECHECK_INTERVAL", "interval_s", float),
        ("SHENYING_AUDIO_RECHECK_TIMEOUT_MS", "timeout_ms", float),
        ("SHENYING_AUDIO_RECHECK_MIN_NEW", "min_new_s", float),
        ("SHENYING_AUDIO_RECHECK_STALE", "stale_s", float),
        ("SHENYING_AUDIO_RECHECK_MIN_VOICED", "min_voiced", float),
    ):
        raw = os.environ.get(env_name)
        if raw:
            try:
                ak[key] = cast(raw)
            except ValueError:
                print(f"[startup] 忽略无法解析的 {env_name}={raw!r}")
    cfg["audio_recheck"] = ak

    # 活体：同样支持环境变量覆盖（演示时要能临时换端口/关掉）
    lv = dict(cfg.get("liveness", {}) or {})
    if os.environ.get("SHENYING_LIVENESS"):
        lv["enabled"] = os.environ["SHENYING_LIVENESS"] not in ("0", "false", "False", "no")
    if os.environ.get("SHENYING_LIVENESS_URL"):
        lv["url"] = os.environ["SHENYING_LIVENESS_URL"]
    if os.environ.get("SHENYING_LIVENESS_KEY"):
        lv["key"] = os.environ["SHENYING_LIVENESS_KEY"]
    raw = os.environ.get("SHENYING_LIVENESS_TIMEOUT_MS")
    if raw:
        try:
            lv["timeout_ms"] = float(raw)
        except ValueError:
            print(f"[startup] 忽略无法解析的 SHENYING_LIVENESS_TIMEOUT_MS={raw!r}")
    cfg["liveness"] = lv

    cfg["face"] = face
    return cfg


# 必须在建后端之前：脚本侧（探针/桌宠）没有 svc_host 注入环境，
# 后端在 import 期就把 key 定死了，晚一步补环境也来不及。
_ensure_upstream_keys()
CFG = load_cfg()
FACE_CFG = CFG.get("face", {}) or {}
FACE = build_face_chain(FACE_CFG)
FUSION_CFG = FusionConfig(**(CFG.get("fusion", {}) or {}))
DEMO = bool((CFG.get("debug", {}) or {}).get("demo_scores", False))
TOKEN = str((CFG.get("auth", {}) or {}).get("token", "dev-token"))
LIMITS = CFG.get("limits", {}) or {}

# ---------------------------------------------------------------- 复核器
# 后端是共享的（无状态 HTTP 客户端），但 Rechecker 实例必须每会话一个：
# 它持有"最近 8 帧"的窗口，两个会话共用会把别人的脸算进你的窗口。
RECHECK_CFG = CFG.get("recheck", {}) or {}


def _build_recheck_backend():
    if not RECHECK_CFG.get("enabled", False):
        return NullRecheck("未启用（configs/server.yaml 的 recheck.enabled=false）")
    url = str(RECHECK_CFG.get("url", "") or "")
    if not url:
        return NullRecheck("启用了但没有配置 recheck.url")
    return RemoteRecheck(
        url,
        key=str(RECHECK_CFG.get("key", "") or ""),
        endpoint=str(RECHECK_CFG.get("endpoint", "/api/v1/detect/cascade")),
        timeout_s=float(RECHECK_CFG.get("timeout_ms", 3000)) / 1000.0,
    )


RECHECK_BACKEND = _build_recheck_backend()


def make_rechecker() -> Rechecker | None:
    """每会话一个复核器；后端不可用时不创建，省掉后台 task。"""
    _ensure_upstream_keys()
    if not RECHECK_BACKEND.available:
        return None
    return Rechecker(
        RECHECK_BACKEND,
        interval_s=float(RECHECK_CFG.get("interval_s", 2.0)),
        window_frames=int(RECHECK_CFG.get("window_frames", 8)),
        min_new_frames=int(RECHECK_CFG.get("min_new_frames", 6)),
        timeout_s=float(RECHECK_CFG.get("timeout_ms", 3000)) / 1000.0,
        fake_threshold=float(RECHECK_CFG.get("fake_threshold", 0.85)),
        escalate_grey=bool(RECHECK_CFG.get("escalate_grey", True)),
        relax_degraded=bool(RECHECK_CFG.get("relax_degraded", False)),
    )


# ---------------------------------------------------------------- 音频复核器
AUDIO_RECHECK_CFG = CFG.get("audio_recheck", {}) or {}


def _build_audio_recheck_backend():
    if not AUDIO_RECHECK_CFG.get("enabled", False):
        return NullAudioRecheck("未启用（configs/server.yaml 的 audio_recheck.enabled=false）")
    url = str(AUDIO_RECHECK_CFG.get("url", "") or "")
    if not url:
        return NullAudioRecheck("启用了但没有配置 audio_recheck.url")
    return RemoteAudioRecheck(
        url,
        key=str(AUDIO_RECHECK_CFG.get("key", "") or ""),
        endpoint=str(AUDIO_RECHECK_CFG.get("endpoint", "/api/v1/detect/voice")),
        timeout_s=float(AUDIO_RECHECK_CFG.get("timeout_ms", 15000)) / 1000.0,
    )


AUDIO_RECHECK_BACKEND = _build_audio_recheck_backend()


def _direct_audio_enabled() -> bool:
    """直判开关：环境变量优先（演示时临时打开），其次 configs。"""
    env = str(os.environ.get("SHENYING_PET_AUDIO_DIRECT") or "").strip().lower()
    if env:
        return env not in ("0", "false", "no", "off")
    return bool(AUDIO_RECHECK_CFG.get("direct", False))


def make_audio_rechecker() -> AudioRechecker | None:
    """每会话一个：环形缓冲、触发节奏都是会话私有的。"""
    _ensure_upstream_keys()
    if not AUDIO_RECHECK_BACKEND.available:
        return None
    return AudioRechecker(
        AUDIO_RECHECK_BACKEND,
        window_s=float(AUDIO_RECHECK_CFG.get("window_s", 4.04)),
        interval_s=float(AUDIO_RECHECK_CFG.get("interval_s", 6.0)),
        min_new_s=float(AUDIO_RECHECK_CFG.get("min_new_s", 2.0)),
        timeout_s=float(AUDIO_RECHECK_CFG.get("timeout_ms", 15000)) / 1000.0,
        min_voiced=float(AUDIO_RECHECK_CFG.get("min_voiced", 0.12)),
        silence_floor_dbfs=float(AUDIO_RECHECK_CFG.get("silence_floor_dbfs", -55.0)),
        stale_s=float(AUDIO_RECHECK_CFG.get("stale_s", 15.0)),
        # A 路径（单句直判）：`SHENYING_PET_AUDIO_DIRECT=1` 或 configs 里
        # `audio_recheck.direct: true` 打开。默认关，包与源码冻结期不改变现行为。
        direct=_direct_audio_enabled(),
        direct_short_s=float(AUDIO_RECHECK_CFG.get("direct_short_s", 2.5)),
    )


# ---------------------------------------------------------------- 真人活体
LIVENESS_CFG = CFG.get("liveness", {}) or {}


def _build_liveness_backend():
    if not LIVENESS_CFG.get("enabled", False):
        return NullLiveness("未启用（configs/server.yaml 的 liveness.enabled=false）")
    url = str(LIVENESS_CFG.get("url", "") or "")
    if not url:
        return NullLiveness("启用了但没有配置 liveness.url")
    return RemoteLiveness(
        url,
        key=str(LIVENESS_CFG.get("key", "") or ""),
        timeout_s=float(LIVENESS_CFG.get("timeout_ms", 10000)) / 1000.0,
    )


LIVENESS_BACKEND = _build_liveness_backend()


def make_liveness_gate() -> LivenessGate:
    """每会话一个闸门：挑战上下文是会话私有的，结算后只留布尔标记。"""
    return LivenessGate(LIVENESS_BACKEND)


def make_chain() -> FaceChain:
    """人脸后端若是 `recheck` 档，必须每会话重建一份。

    `RecheckFaceAnalyzer` 要把"取哪一份复核结论"绑到会话自己的复核器上；
    模块级共享的 analyzer 被两个会话同时 bind，就会让 A 会话读到 B 会话的分数。
    """
    if FACE.analyzer.name == "recheck":
        return build_face_chain(CFG.get("face", {}) or {})
    return FACE

app = FastAPI(title="ShenYing Authenticity Service", version=PROTOCOL_VERSION)

# 跨源：前端壳子（5号）要能离开 8000 单独预览（比如 5号 把静态服务挪到 8010），
# 浏览器就会把它对 /api/* 的调用当跨源请求拦下来。
# 只放行**本机回环**的源，别的源一律不放——服务本身也只绑 127.0.0.1，
# 加这一段不会把口子开到网络上去。
# 要关掉：环境变量 SHENYING_CORS=0（排错时用来确认"是不是 CORS 挡的"）。
if os.getenv("SHENYING_CORS", "1") != "0":
    from fastapi.middleware.cors import CORSMiddleware

    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=r"^(http://(127\.0\.0\.1|localhost):\d+|null)$",
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["*"],
        max_age=600,
    )

    # file:// 加载的壳（Electron）访问 127.0.0.1 属于 Chromium 的「私有网络请求」（PNA）：
    # 预检会带 Access-Control-Request-Private-Network: true，响应必须回
    # Access-Control-Allow-Private-Network: true，否则渲染进程直接 Failed to fetch。
    # 症状：首页统计能出来（简单请求不预检），桌宠页全「离线」（带 X-API-Key 触发预检）。
    # 注意 Starlette 的 CORSMiddleware 见到 PNA 预检头会直接 400，所以这一支要在
    # CORS 之前自己应答（本中间件比 add_middleware 的更新，处于更外层）。
    @app.middleware("http")
    async def _pna(request, call_next):
        wants_pna = request.headers.get("access-control-request-private-network", "").lower() == "true"
        if wants_pna and request.method == "OPTIONS":
            origin = request.headers.get("origin", "") or "null"
            resp = Response(status_code=204)
            resp.headers["Access-Control-Allow-Origin"] = origin
            resp.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, DELETE, OPTIONS"
            asked = request.headers.get("access-control-request-headers")
            if asked:
                resp.headers["Access-Control-Allow-Headers"] = asked
            resp.headers["Access-Control-Allow-Private-Network"] = "true"
            resp.headers["Access-Control-Max-Age"] = "600"
            return resp
        resp = await call_next(request)
        if wants_pna:
            resp.headers["Access-Control-Allow-Private-Network"] = "true"
        return resp

LIVE: dict[str, Session] = {}
RECENT: list[dict] = []
IP_COUNT: dict[str, int] = defaultdict(int)
STARTED = time.time()

# 只读订阅者（前端面板）。永不参与标定、永不改 Session 状态。
VIEWERS: set[WebSocket] = set()
# 面板去重：同一会话每秒最多 5 条、内容没变则 2 秒保活一条。
# 之所以要它：上行 12fps 的回包原样转发时，面板每秒收到十几条"除了 seq 全一样"
# 的消息，前端每条都重渲染，而且"分数没变"和"分数在抖"看起来一模一样。
VIEW_FILTER = ViewFilter()
VIEW_IP_COUNT: dict[str, int] = defaultdict(int)
# 每个会话最近一条下行，供 viewer 连上时补发，否则新面板要等下一刻才有数
LAST_REPLY: dict[str, str] = {}

# REST 侧的活体挑战（challenge_id -> 闸门）。WS 那条路用的是会话自带闸门，两者互不影响。
LV_GATES: dict[str, LivenessGate] = {}
ACTION_NAMES = {"mouth": "张嘴", "turn_left": "向左转头", "turn_right": "向右转头",
                "blink": "眨眼", "flash": "闪光"}


def _token_of(headers) -> str:
    """从 Authorization: Bearer 或 X-API-Key 取令牌。"""
    auth = headers.get("authorization", "") or ""
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return (headers.get("x-api-key", "") or "").strip()


_CORS_ORIGIN_RE = re.compile(r"^http://(127\.0\.0\.1|localhost):\d+$")


def _with_cors(resp: JSONResponse, request: Request) -> JSONResponse:
    """给错误响应补跨域头（47 §六：401/400 不带头，页面只看到"跨域"看不到原因）。"""
    origin = request.headers.get("origin") or ""
    if origin and (_CORS_ORIGIN_RE.match(origin) or origin == "null"):
        resp.headers["access-control-allow-origin"] = origin
        resp.headers["vary"] = "Origin"
    return resp


@app.middleware("http")
async def _require_token(request: Request, call_next):
    """全局鉴权：除 /healthz 外的 /api/* 都必须带令牌。

    只读的 /api/model-info、/api/sessions 以前谁都能读，只因为绑在 127.0.0.1
    才没出事；一旦为了演示改成 0.0.0.0，判定与会话统计就全公开了。
    """
    path = request.url.path
    # CORS 预检（浏览器自动发的 OPTIONS）**不能要令牌**：浏览器不会在预检里带
    # 自定义头（X-API-Key），要了就永远是 401，前端只看到"跨源被挡"。
    # 预检本身不含数据、也不执行任何逻辑，放行没有风险。
    if request.method == "OPTIONS":
        return await call_next(request)
    # 2号 2026-12-08 16:20 拍板：/api/stats 与 /api/kb 是**只读、免 token**。
    # 只放 GET，且限定这两个精确路径——不给 /api/* 整体开口子。
    # 2号 2026-12-08 19:25 补：/api/qa/* 是防骗知识库门面（固定答案 + 公开法条，
    # 不调模型、不含任何密钥），页面首屏就要读；要令牌等于演示时必然 401。
    # 白名单是**精确路径**：GET 七个（stats / stats-sessions / kb / pet-settings /
    # pet-consent / qa-health / qa-suggestions），POST 只放 agent；其余 /api/* 一律要令牌。
    # pet-consent 是 2026-12-09 12:55 补的：页面要显示"已授权/未授权"，
    # 它只回 granted/granted_at/scope/version，不含任何密钥或音频；写入仍要令牌。
    # stats-sessions 是 2026-12-09 14:0x 补的（5号 历史回看要逐条列表）：
    # 与 /api/stats 同源同窗口，只是把账本尾部摊成行，同样是只读。
    if request.method == "GET" and path in (
            "/api/stats", "/api/stats/sessions", "/api/kb", "/api/pet/settings",
            "/api/pet/consent", "/api/qa/health", "/api/qa/suggestions"):
        return await call_next(request)
    if request.method == "POST" and path == "/api/qa/agent":
        return await call_next(request)
    if path.startswith("/api/") and _token_of(request.headers) != TOKEN:
        return _with_cors(JSONResponse(
            {"ok": False, "code": "UNAUTHORIZED", "msg": "缺少或错误的令牌",
             "detail": {"hint": "Authorization: Bearer <token> 或 X-API-Key: <token>"}},
            status_code=401,
        ), request)
    return await call_next(request)


async def _broadcast(text: str) -> None:
    """把一条消息推给所有只读订阅者；坏掉的连接就地剔除。"""
    for v in list(VIEWERS):
        try:
            await v.send_text(text)
        except Exception:  # noqa: BLE001
            VIEWERS.discard(v)


async def _broadcast_frame(sid: str, reply: str) -> None:
    """转发给面板：与采集端拿到的是同一条 score，只多包一层 type/sid。

    这里复用同一个 reply 字符串而不是重新构造消息，避免两条通道的字段
    将来各改各的、面板和客户端看到不一样的东西。

    去重（2026-12-04）：`ViewFilter` 按"面板真会看到的内容"算指纹，
    seq/t/latency 这类每帧都变的字段不参与比较；内容没变就压掉，
    最多 5 条/秒，另外 2 秒保活一条（否则面板分不清"稳定"和"断线"）。
    """
    if not VIEWERS:
        return
    try:
        obj = json.loads(reply)
    except (ValueError, TypeError):
        return
    if not VIEW_FILTER.should_send(sid, obj, time.monotonic()):
        return
    obj["type"] = "frame"
    obj["sid"] = sid
    await _broadcast(json.dumps(obj, ensure_ascii=False))


async def _broadcast_session(event: str, sid: str, summary: dict) -> None:
    if not VIEWERS:
        return
    await _broadcast(json.dumps({"type": "session", "event": event, "sid": sid,
                                 "summary": summary}, ensure_ascii=False))


def _say(msg: str) -> None:
    """启动日志统一走这里：**必须 flush**。

    被 svc_host / 重定向拉起时 stdout 是管道不是终端，Python 会按块缓冲（约 8KB），
    启动信息要等到攒满才落盘——表现就是"日志里根本没有启动那几行"，
    而这恰恰是调参时最想看的。2026-12-03 在这里踩过一次，改成显式 flush。

    另外：Windows 控制台默认 GBK，日志里只要有一个编码不出来的字符
    （警告符之类），print() 就抛 UnicodeEncodeError；这条恰好写在 startup 事件里，
    异常会把整个服务端启动打回去（12-11 现场 "Application startup failed. Exiting."
    的根因就是一条带警告符的 warning）。所以这里按 stdout 的实际编码做一次
    errors="replace" 的安全输出。
    """
    enc = getattr(sys.stdout, "encoding", None) or "utf-8"
    try:
        safe = str(msg).encode(enc, "replace").decode(enc, "replace")
    except Exception:
        safe = str(msg)
    print(safe, flush=True)


@app.on_event("startup")
async def _startup() -> None:
    info = FACE.info()
    _say(f"[startup] face backend={info['backend']} available={info['available']} reason={info['reason']}")
    for a in info["attempts"]:
        _say(f"[startup]   尝试 {a['backend']}: available={a['available']} {a['reason']}")
    if DEMO:
        _say("[startup] ⚠ demo_scores=true，下行分数为伪造值，仅供联调")
    # 预热整脸生成轴的可用性判断：首次 autoload 要读 1.2 GB ONNX 的元信息，实测量到 5069ms；
    # 而 /healthz 是在 async 函数里同步调它的，不能让页面首屏撞上这 5 秒（之前每次 2 秒、
    # 现在只慢第一次）。放后台线程算一次，结果进 30 秒缓存。
    try:
        import threading as _threading
        _threading.Thread(target=lambda: _generated_state(force=True),
                          name="gen-warm", daemon=True).start()
    except Exception as exc:                          # pragma: no cover
        _say(f"[startup] 生成轴预热线程起不来：{type(exc).__name__}: {exc}")
    _say(f"[startup] recheck backend={RECHECK_BACKEND.name} available={RECHECK_BACKEND.available} "
         f"{RECHECK_BACKEND.reason or ''}")
    _say(f"[startup] audio_recheck backend={AUDIO_RECHECK_BACKEND.name} "
         f"available={AUDIO_RECHECK_BACKEND.available} {AUDIO_RECHECK_BACKEND.reason or ''}")
    # 兜底校验：配了 url 但服务没起来时，明确告警而不是等到第一个会话才发现。
    # 此时不替换后端（后端替换成 Null 会让人以为"功能没做"），只让日志和
    # /api/model-info 把真实原因说清楚；每次复核失败也都会记进 stats.errors。
    if RECHECK_BACKEND.available:
        ok, why = _probe_http(str(RECHECK_CFG.get("url", "")), str(RECHECK_CFG.get("key", "")))
        if not ok:
            _say(f"[startup] ⚠ 人脸复核器不可达（{why}），复核将失败并记为 uncertain；"
                 f"轻量通道不受影响")
    if AUDIO_RECHECK_BACKEND.available:
        ok, why = _probe_http(str(AUDIO_RECHECK_CFG.get("url", "")), str(AUDIO_RECHECK_CFG.get("key", "")))
        if not ok:
            _say(f"[startup] ⚠ 音频复核器不可达（{why}），音频通道将退回只报链路指标")
    # 生效阈值一次打全：调参时最常见的误会就是"我明明改了 yaml"，
    # 而实际生效的可能是环境变量或代码默认值。打出来就不用猜了。
    from server.core.degradation import GRADE_FACTOR as _GF

    _say(f"[startup] 生效阈值 fusion: enter_p={FUSION_CFG.enter_p} exit_p={FUSION_CFG.exit_p} "
         f"enter_hits={FUSION_CFG.enter_hits} ema_alpha={FUSION_CFG.ema_alpha} "
         f"audio_ai_threshold={FUSION_CFG.audio_ai_threshold} "
         f"grade_factor={{{', '.join(f'{k}: {v:.2f}' for k, v in sorted(_GF.items()))}}}")
    _say(f"[startup] 生效阈值 recheck: interval_s={RECHECK_CFG.get('interval_s')} "
         f"stale_s={FACE_CFG.get('recheck_stale_s')} "
         f"timeout_s={(RECHECK_CFG.get('timeout_ms') or 0) / 1000:.1f} "
         f"window_frames={RECHECK_CFG.get('window_frames')}")
    _say(f"[startup] 生效阈值 audio_recheck: interval_s={AUDIO_RECHECK_CFG.get('interval_s')} "
         f"window_s={AUDIO_RECHECK_CFG.get('window_s')} "
         f"stale_s={AUDIO_RECHECK_CFG.get('stale_s')} "
         f"timeout_s={(AUDIO_RECHECK_CFG.get('timeout_ms') or 0) / 1000:.1f} "
         f"silence_floor_dbfs={AUDIO_RECHECK_CFG.get('silence_floor_dbfs', -55)}")


def _probe_http(base: str, key: str) -> tuple[bool, str]:
    """探一下对端 /api/health（顺手验证鉴权），只用于启动日志。"""
    import urllib.error
    import urllib.request

    if not base:
        return False, "url 为空"
    url = base.rstrip("/") + "/api/health"
    req = urllib.request.Request(url, headers={"X-API-Key": key} if key else {})
    try:
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            return resp.status == 200, f"HTTP {resp.status}"
    except urllib.error.HTTPError as e:
        return False, f"HTTP {e.code}"
    except Exception as e:  # noqa: BLE001
        return False, f"{type(e).__name__}"



# 上游 /api/health 的降级信息：5号 19:20 要页面能看见「上游自报降级」。
# 页面直连 20091 会被 403（上游也校验 key），所以由这里代问一次、15 秒缓存，
# 拿不到就**不带这个键**（缺字段前端静默不生效，不会误红）。
_UP_HEALTH: dict = {"t": 0.0, "degraded": None, "front": None, "ttl": 15.0}


def _upstream_health_sync():
    """问上游 /api/health，返回 (degraded, front.detector)；失败给 (None, None)。"""
    import json
    import urllib.request

    base = str(RECHECK_CFG.get("url", "") or "")
    key = str(RECHECK_CFG.get("key", "") or "")
    if not base:
        return None, None
    i = base.find("/api/")
    root = base[:i] if i > 0 else base.rstrip("/")
    req = urllib.request.Request(root.rstrip("/") + "/api/health",
                                 headers={"X-API-Key": key} if key else {})
    try:
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except Exception:
        return None, None
    if not isinstance(data, dict):
        return None, None
    # 上游走统一信封：{"code": 0, "data": {...}}，字段都在 data 里
    if isinstance(data.get("data"), dict):
        data = data["data"]
    deg = data.get("degraded")
    models = data.get("models") if isinstance(data.get("models"), dict) else {}
    front = models.get("front") if isinstance(models.get("front"), dict) else {}
    det = (front or {}).get("detector")
    return (deg if isinstance(deg, list) else None), (det if isinstance(det, str) else None)


def _upstream_health():
    now = time.time()
    ttl = float(_UP_HEALTH.get("ttl") or 15.0)
    if now - float(_UP_HEALTH.get("t") or 0.0) < ttl:
        return _UP_HEALTH["degraded"], _UP_HEALTH["front"]
    deg, det = _upstream_health_sync()
    _UP_HEALTH.update(t=now, degraded=deg, front=det)
    return deg, det

@app.get("/healthz")
async def healthz() -> dict:
    # 降级信息只做锦上添花：拿不到就不带键，别拖慢首屏（15 秒缓存 + 线程里问）。
    _deg, _det = await asyncio.to_thread(_upstream_health)
    # 2号 2026-12-07 23:05 拍板（Q「服务状态」）：手工起 `dist\ShenYingServer` 那条路不会跑
    # `_ensure_upstream_keys()`，整脸生成轴会**静默**不工作（`/ws/view` 推的帧里连
    # `generated` 键都没有）。改启动顺序风险更大，所以按他倾向的方案 2：**把静默变可见**。
    gen_ok, gen_why = _generated_state()
    payload = {
        "ok": True,
        "version": PROTOCOL_VERSION,
        "uptime_s": round(time.time() - STARTED, 1),
        "sessions": len(LIVE),
        "face_backend": FACE.analyzer.name,
        "recheck_backend": RECHECK_BACKEND.name,
        "audio_recheck_backend": AUDIO_RECHECK_BACKEND.name,
        "generated_available": gen_ok,
        "generated_reason": gen_why,
    }
    if _deg is not None:
        payload["degraded"] = _deg
    if _det is not None:
        payload["front_detector"] = _det
    return payload


_GEN_CACHE: dict = {"t": 0.0, "ok": False, "why": "", "ttl": 30.0}


def _generated_state(force: bool = False) -> tuple[bool, str]:
    """整脸生成判定头当前可不可用（30 秒 TTL 缓存 + 已加载就不再 autoload）。

    2026-12-09 16:50：原来每次都调 `autoload()`，而那句"幂等：已加载时只是回读状态"
    **是错的**——实测量到连续三次 2090 / 2140 / 1936 ms，每次都在重建 1.2 GB ONNX session，
    而 `/healthz` 是 async 里同步跑它，等于每次调用堵事件循环 2 秒（页面「服务在线」胶囊、
    桌宠页「重测」都会触发）。所以这里两层：先看 30 秒缓存，再看 `gh.loaded()`。
    """
    try:
        from server.core.face import generated_head as gh
    except Exception as exc:                      # noqa: BLE001
        return False, f"导入失败：{type(exc).__name__}"
    if not getattr(gh, "IMPLEMENTED", False):
        return False, "判定头未实现（空壳）"
    now = time.time()
    if (not force) and now - float(_GEN_CACHE.get("t") or 0.0) < float(_GEN_CACHE.get("ttl") or 30.0):
        return bool(_GEN_CACHE["ok"]), str(_GEN_CACHE["why"])
    mode = str(getattr(gh, "MODE", "off"))
    if mode == "off":
        _GEN_CACHE.update(t=now, ok=False, why="判定头开关关闭（MODE=off）")
        return False, "判定头开关关闭（MODE=off）"
    try:
        if gh.loaded():                            # 已经加载过：只回读，不重建 session
            thr = float(getattr(gh, "THR", 0.0) or 0.0)
            _GEN_CACHE.update(t=now, ok=True, why=f"ok（mode={mode} thr={thr:.2f}）")
            return True, str(_GEN_CACHE["why"])
        ok, why = gh.autoload(mode)
    except Exception as exc:                      # noqa: BLE001
        return False, f"加载失败：{type(exc).__name__}: {exc}"
    _GEN_CACHE.update(t=now, ok=bool(ok), why=str(why)[:120])
    return bool(ok), str(why)[:120]


@app.get("/api/model-info")
async def model_info() -> dict:
    # 上游晚起（1.2GB 权重冷启 30~90 秒）时，启动那一刻的探测结论会一直缓存成
    # available=false。这里做一次自愈重探：查状态本来就不该有副作用，但让"现在
    # 到底通不通"反映的是此刻，而不是启动那一刻。
    reprobe = getattr(RECHECK_BACKEND, "reprobe", None)
    if not RECHECK_BACKEND.available and callable(reprobe):
        await asyncio.to_thread(reprobe)
    rk = dict(RECHECK_CFG)
    rk.pop("key", None)  # 密钥不出现在任何响应里
    ak = dict(AUDIO_RECHECK_CFG)
    ak.pop("key", None)
    # 生效值，不是 yaml 原值：`direct` 可以被 `SHENYING_PET_AUDIO_DIRECT` 临时覆盖，
    # 只回 yaml 的话页面/看板会显示 false 而实际在直判（12-13 自测就踩了这个坑）。
    ak["direct"] = _direct_audio_enabled()
    return {
        "protocol": PROTOCOL_VERSION,
        "demo_scores": DEMO,
        "face": FACE.info(),
        "audio": {
            "backend": AUDIO_RECHECK_BACKEND.name,
            "available": bool(AUDIO_RECHECK_BACKEND.available),
            "reason": AUDIO_RECHECK_BACKEND.reason,
            "config": ak,
        },
        "fusion": FUSION_CFG.__dict__,
        "recheck": {
            "backend": RECHECK_BACKEND.name,
            "available": bool(RECHECK_BACKEND.available),
            "reason": RECHECK_BACKEND.reason,
            "config": rk,
        },
    }


@app.get("/api/sessions")
async def sessions() -> dict:
    # 2号 2026-12-08 19:26：`first_alarm_ms` 对外只认"3 票确认后的 high"；
    # `first_frame_high_ms`（第一帧过 enter_p）是内部观测，**不能漏给前端**，
    # 否则页面会把它当成"告警时刻"，和 ledger 里的口径对不上。
    live = [_public_session(s) for s in LIVE.values()]
    # 2号 2026-12-09 16:45：页面首屏按 `sessions` 读（顶层原来只有 live/recent，
    # 拿不到就永远是空列表）。加别名不改旧键，页面两边都能读。
    return {"live": live, "recent": RECENT[-10:], "sessions": live}


def _session_reason(snap: dict) -> str:
    """给这一路会话一个**单值**结论原因，供页面选文案（2号 2026-12-09 16:45）。

    2026-12-09 17:45：实现挪进 `server/core/session_reason.py`，因为 `/ws/view` 的
    `fused` 也要带同一个值（`Session._fused_snapshot` 调 `reason_of`），两处不能各写一套。
    这里保留函数名，测试与 `_public_session` 继续用它。
    """
    return reason_of(snap)


def _public_fields(snap: dict) -> dict:
    """对外字段收口：live 与 recent 都走这里，别各写一套。

    - 去掉 `first_frame_high_ms`（内部观测；2号 12-08 口径：对外只认三票后的
      `first_alarm_ms`）。2026-12-09 18:45：之前只有 live 走了这步，`recent`
      是裸 summary，所以关掉的会话仍会把它漏给前端。
    - `counters` 原先只挂在 WS 的 `fused` 里，4号 要用 HTTP 验收"上游 2102 涨没涨"
      就得抓 WS 帧；放到顶层只增字段、不改旧键。
    - `level`/`p` 由 `Session.summary()` 补（2号 18:28 要页面按它对账）。
    """
    snap.pop("first_frame_high_ms", None)
    snap["reason"] = snap.get("reason") or _session_reason(snap)
    snap["level"] = str(snap.get("level") or "")
    snap["counters"] = counters_of(snap)
    # 5号 2026-12-09 18:44：抽屉里要能分清"窗口里真没人"与"我们的框错位"。
    # 判据与盯盘闸门同源（`session_reason.is_frame_misalign`），避免两处各说一套。
    snap["frame_misalign"] = is_frame_misalign(snap)
    return snap


def _public_session(ses) -> dict:
    return _public_fields(ses.summary())


# ---------------------------------------------------------------- 统计与知识库
# 5号 2026-12-08 16:08：「检测统计」页现在是预留端口（没有任何内容），
# 「防骗知识库」页报「未读到知识库：HTTP 404」。要真数据得有这两个接口。
#
# 统计口子的取法（老实说）：会话结束时从最后一条 reply 里取 level/p 累加，
# 进程重启即归零——所以返回里带 `since`，页面写「自服务启动以来」就不会说假话。
# 不落盘是有意的：这是演示指标，不是账本；要 7 天趋势得另开账本（见 doc 46 的"未做"）。
def _level_of(text: str | None) -> dict:
    """从一条 score 回包里取 level / p / generated_alert。坏数据一律当空。

    2026-12-09 14:05 修：原来只读**顶层** `level`/`p`，而 score 回包把它们放在
    `fused` 里面（`{"seq":…, "fused":{"level":"high","ema":0.83,…}}`），于是账本里
    每一行都是 `level=null / p=null`——连"确实告了警"的那几场也是 null
    （`first_alarm_ms=16375` 与 `level=null` 并存，就是这里的证据）。
    现在优先读 `fused`，读不到再退回顶层（兼容老格式）。
    `fused` 里的伪造概率叫 `ema`（指数平滑值），对外口径就是"平滑伪造概率"，故映射成 `p`。
    """
    try:
        d = json.loads(text or "{}")
    except Exception:  # noqa: BLE001
        return {}
    if not isinstance(d, dict):
        return {}
    fused = d.get("fused")
    src = fused if isinstance(fused, dict) and fused else d
    out: dict = {}
    if "level" in src:
        out["level"] = src.get("level")
    if "p" in src:
        out["p"] = src.get("p")
    elif "ema" in src:
        out["p"] = src.get("ema")
    ga = src.get("generated_alert") or d.get("generated_alert")
    if isinstance(ga, dict):
        out["generated"] = ga.get("score")
    return out


def _grades_of(snap: dict) -> dict:
    """把 summary() 的 grades 规整成 {"0":n,"1":n,"2":n}。

    json 只认字符串键，直接 dict(grades) 会写成 {0:..}（读回来是 "0"，写的时候看着
    像没问题）；这里统一成字符串，读侧不用猜。缺失/异常一律补 0，方便页面直接相加。
    """
    out = {"0": 0, "1": 0, "2": 0}
    try:
        raw = snap.get("grades") or {}
        for k in ("0", "1", "2", 0, 1, 2):
            if k in raw:
                out[str(k)] = int(raw[k] or 0)
    except Exception:  # noqa: BLE001
        pass
    return out


def _heavy_ratio(snap: dict) -> float | None:
    """2 档（重糊）占全部帧的比例。零帧返回 None。

    为什么单独有这一项：`degraded_ratio` 把 1 档也算"退化"，而这条链路上
    1 档是**常态基线**（DPI 缩放 + 一次 JPEG），所以它恒在 0.95~1.0 之间摆动，
    对"画质有没有被磨坏"没有分辨力（3号 2026-12-09 16:20 用 12 张真人补丁复算，
    9 张落在 0 档；我们这条链把同样的脸压进 1 档）。真正影响判定的是 2 档。
    """
    g = _grades_of(snap)
    total = sum(g.values())
    if total <= 0:
        return None
    return round(g["2"] / total, 3)


def _mild_ratio(snap: dict) -> float | None:
    """1 档（轻糊）占比。和 `_heavy_ratio` 成对给，页面想算"清晰帧"就用 1-两档。"""
    g = _grades_of(snap)
    total = sum(g.values())
    if total <= 0:
        return None
    return round(g["1"] / total, 3)


def _degraded_ratio(snap: dict) -> float | None:
    """退化帧占比 =（1 档 + 2 档）/ 总帧。没有帧时返回 None（页面显示「—」，不写 0）。

    「退化」沿用 server/core/degradation.py 的三档定义：0 清晰、1 轻糊、2 重糊。
    **注意**：本链路上 1 档是常态，这个值通常接近 1.0，不能读成"画面全废了"；
    要判断"画质是否已经影响结论"，看 `_heavy_ratio`。
    """
    g = _grades_of(snap)
    total = sum(g.values())
    if total <= 0:
        return None
    return round((g["1"] + g["2"]) / total, 3)


def _record_session_close(ses, sid: str) -> None:
    """会话关闭时往账本写一行（只写账本，不攒内存计数）。失败不能影响收尾。"""
    try:
        snap = dict(ses.summary())
        last = _level_of(LAST_REPLY.get(sid))
        _ledger_append({
            "ts": round(time.time(), 3),
            "sid": sid,
            "level": last.get("level"),
            "p": last.get("p"),
            "duration_s": round(float(snap.get("duration_s") or 0.0), 1),
            "face_frames": int(snap.get("face_frames") or 0),
            "generated": last.get("generated"),
            # 会话内打点（2号 18:40）：没告警过就是 None，不写 0
            "first_alarm_ms": snap.get("first_alarm_ms"),
            "first_frame_high_ms": snap.get("first_frame_high_ms"),
            # 画质分级（5号 2026-12-09 14:11：页面「平均退化帧占比」一直是「—」）
            "grades": _grades_of(snap),
            "degraded_ratio": _degraded_ratio(snap),
            # 5号 的「平均退化帧占比」KPI 一直在 1.0 附近抖（1 档是常态基线），
            # 所以把 2 档单拎出来；mild 档也留着，页面想显示"清晰帧占比"能直接减。
            "heavy_ratio": _heavy_ratio(snap),
            "mild_ratio": _mild_ratio(snap),
            # 2026-12-09 18:10：会话关掉后仍要能回答"为什么没结论"。
            # `patch_no_face` 依赖 gen_calls 当分母，所以两个计数一起落。
            "reason": snap.get("reason"),
            "gen_calls": int(snap.get("gen_calls") or 0),
            "gen_gate_noface": int(snap.get("gen_gate_noface") or 0),
            "patch_px_median": snap.get("patch_px_median"),
            # 4号 17:34 按 2号 18:05 契约要的第五个计数：上游 2102 次数。
            # 与 `gen_gate_noface` 分开落盘，复盘时才分得清"上游找不到脸"和"我们自检找不到脸"。
            "no_face_upstream": int((snap.get("recheck") or {}).get("no_face_2102") or 0),
            # 2号 18:02：2102 分两种成因，别混在一起记账。
            # 补丁短边 <200px 时报"未检测到人脸"属正常（这块里塞不下脸），
            # 只有 >=200px 还报 2102 才值得怀疑框错位/朝向/侧脸。
            "no_face_upstream_tiny": int((snap.get("recheck") or {}).get("no_face_2102_tiny") or 0),
            # 2026-12-09 19:40：安静被跳过的音频窗口数（会话量，来自本会话的复核器）。
            "silent_skips": int(((snap.get("audio_recheck") or {}).get("silent_skips")) or 0),
            # 2号 18:02 决定：账本**不**套 `counters` 对象，保持平铺（一行一条，能按列过滤）。
            # 他以为四个计数早都平铺了，实际只有 `face_frames`/`gen_gate_noface` 在，
            # 另外两个从来没落过盘 —— 补齐它们，平铺才真的成立：
            #   no_result   = faces_no_result  （上游给了回话但没结论，2102/超时都算）
            #   too_small   = small_face_frames（我们自检就判"脸太小不判"）
            "faces_no_result": int(snap.get("faces_no_result") or 0),
            "small_face_frames": int(snap.get("small_face_frames") or 0),
            # 5号 18:44：账本也落一个布尔，抽屉直接读，不用自己拿三个数算。
            "frame_misalign": is_frame_misalign(snap),
        })
    except Exception as e:  # noqa: BLE001
        print(f"[stats] 记账失败（不影响会话收尾）：{type(e).__name__}: {e}")


def _kb_path() -> Path:
    """知识库文件在哪。

    2026-12-09 13:55 修：原来写 `Path(__file__).parents[2]/data/kb.json`，
    源码模式碰巧对（=程序/data/kb.json），**打包后错**——frozen 下
    `__file__` 在 `_internal\\server\\api\\main.py`，parents[2] 落到 `_internal`，
    于是 `/api/kb` 与 `/api/qa/health` 在打包版里恒 0 卡（5号 12:33 报的就是这个）。
    现在按优先级找：环境变量 → exe 同级 data/ → _internal/data/ → 源码位置。
    """
    env = os.environ.get("SHENYING_KB")
    cands = [Path(env)] if env else []
    cands += [ROOT / "data" / "kb.json",
              ROOT / "_internal" / "data" / "kb.json",
              Path(__file__).resolve().parents[2] / "data" / "kb.json"]
    for c in cands:
        if c.is_file():
            return c
    return cands[0]


_KB_PATH = _kb_path()
_KB_CACHE: dict = {"mtime": None, "data": None}


def _load_kb() -> dict:
    """按 mtime 热加载 data/kb.json（2号 2026-12-08 16:20 指定的数据源）。

    文件不存在时返回**空列表**而不是 500——前端要能优雅空态（他明确要求的）。
    """
    if not _KB_PATH.is_file():
        return {"items": [], "updated_at": None,
                "note": f"知识库文件还不存在：{_KB_PATH}"}
    mtime = _KB_PATH.stat().st_mtime
    if _KB_CACHE["mtime"] != mtime:
        raw = json.loads(_KB_PATH.read_text(encoding="utf-8") or "{}")
        items = raw.get("items") if isinstance(raw, dict) else raw
        items = items or []
        for it in items:
            it.setdefault("tags", [])
            it.setdefault("body", "")
        _KB_CACHE["data"] = {"items": items,
                             "updated_at": raw.get("updated_at") if isinstance(raw, dict) else None}
        _KB_CACHE["mtime"] = mtime
    return dict(_KB_CACHE["data"])


# ---- 统计账本：会话关闭时 append 一行 JSONL（2号 要 range=week|month，光靠内存不够）
def _ledger_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    d = Path(base) / "ShenYingGuard"
    d.mkdir(parents=True, exist_ok=True)
    return d / "stats_ledger.jsonl"


def _ledger_append(rec: dict) -> None:
    try:
        with _ledger_path().open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception as e:  # noqa: BLE001
        print(f"[stats] 写账本失败（不影响会话收尾）：{type(e).__name__}: {e}")


def _ledger_read(days: int) -> list[dict]:
    p = _ledger_path()
    if not p.is_file():
        return []
    cutoff = time.time() - days * 86400
    out: list[dict] = []
    try:
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except Exception:  # noqa: BLE001
                continue
            ts = rec.get("ts")
            if isinstance(ts, (int, float)) and ts >= cutoff:
                out.append(rec)
    except Exception as e:  # noqa: BLE001
        print(f"[stats] 读账本失败：{type(e).__name__}: {e}")
    return out


def _pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    k = max(0, min(len(s) - 1, int(round(q * (len(s) - 1)))))
    return round(s[k], 1)


@app.get("/api/stats")
async def stats(range: str = Query(default="week")) -> dict:
    """检测统计（只读、免 token）。字段按 2号 2026-12-08 16:20 定的形状。

    range=week|month。数据来自 stats_ledger.jsonl（会话关闭时写一行），
    所以跨重启也有历史；`sessions` 只算已结束的会话。
    """
    days = 30 if range == "month" else 7
    recs = _ledger_read(days)
    # 2号 2026-12-08 16:20 定的口径：`sessions` 只算**至少判定过一次**的会话。
    # 2026-12-09 14:15 修：原来直接把账本行数当会话数，于是"连了 5 秒、一帧没发"的
    # 空会话也算进分母，命中率被稀释成"看起来总也判不出来"。`level` 为空的行只说明
    # 这一场没有任何一路给过结论（它仍会被 /api/stats/sessions 列出来）。
    judged = [r for r in recs if r.get("level")]

    sessions = len(judged)
    ai_hits = sum(1 for r in judged if r.get("level") == "high")
    by_level = {"high": 0, "grey": 0, "low": 0}
    for r in judged:
        lv = r.get("level")
        if lv == "high":
            by_level["high"] += 1
        elif lv == "grey":
            by_level["grey"] += 1
        elif lv in ("normal", "low"):
            by_level["low"] += 1

    by_day_map: dict[str, dict] = {}
    for r in judged:
        day = time.strftime("%Y-%m-%d", time.localtime(r.get("ts") or 0))
        d = by_day_map.setdefault(day, {"date": day, "sessions": 0, "ai_hits": 0})
        d["sessions"] += 1
        if r.get("level") == "high":
            d["ai_hits"] += 1

    firsts = [r["first_alarm_ms"] for r in judged if isinstance(r.get("first_alarm_ms"), (int, float))]
    return {
        "range": "month" if days == 30 else "week",
        "totals": {
            "sessions": sessions,
            "ai_hits": ai_hits,
            "hit_rate": round(ai_hits / sessions, 3) if sessions else None,
            # 5号 2026-12-09 14:11：「平均退化帧占比」KPI 一直空，账本这行原本没存画质分级。
            # 只对**有值**的场次求平均（老行没有 grades，不能按 0 算，否则平均数被拉低）。
            "degraded_ratio": (round(sum(dr) / len(dr), 3) if (dr := [
                r["degraded_ratio"] for r in judged
                if isinstance(r.get("degraded_ratio"), (int, float))]) else None),
            # 同口径的平均（只对**有值**的场次平均）：2 档占比才是"画质影响判定"的那个数。
            "heavy_ratio": (round(sum(hr) / len(hr), 3) if (hr := [
                r["heavy_ratio"] for r in judged
                if isinstance(r.get("heavy_ratio"), (int, float))]) else None),
            # 1 档占比（轻退化，本链路常态基线）。给 5号 做"轻/重"两段的对照，
            # 三个数一起看才分得清"画面糊"和"画面糊到影响判定"。
            "mild_ratio": (round(sum(mr) / len(mr), 3) if (mr := [
                r["mild_ratio"] for r in judged
                if isinstance(r.get("mild_ratio"), (int, float))]) else None),
            "face_frames": sum(int(r.get("face_frames") or 0) for r in judged),
        },
        "first_alarm_ms": {
            "p50": _pct(firsts, 0.50),
            "p95": _pct(firsts, 0.95),
            "samples": len(firsts),
        },
        "by_day": [by_day_map[k] for k in sorted(by_day_map)],
        "by_level": by_level,
        "live": len(LIVE),
        "note": ("由 stats_ledger.jsonl 聚合；sessions 只算至少判定过一次的会话"
                 "（level 为空的行只出现在 /api/stats/sessions 里）；"
                 "first_alarm_ms 需要会话内打点，samples 可能为 0"),
    }


@app.get("/api/stats/sessions")
async def stats_sessions(limit: int = Query(default=10, ge=1, le=100)) -> dict:
    """逐条历史会话（只读、免 token）。5号 2026-12-09 13:52 要的形状。

    为什么单开一条而不复用 `/api/sessions?recent=1`：`/api/sessions` 是**进程内**
    的会话表（重启即空），这份是**落盘账本**；两套语义混在一个路由里，前端迟早
    会拿错。
    字段口径：`level` 用账本原值（`high`/`grey`/`low`/`null`），`p`/`generated`/
    `first_alarm_ms` 没有就是 `null`（页面显示「—」）。**不含 `first_frame_high_ms`**：
    2号 定的对外口径是"三票确认后的 high"，首帧 high 只做内部。
    """
    recs = _ledger_read(30)          # 与 /api/stats?range=month 同窗口
    recs.sort(key=lambda r: r.get("ts") or 0, reverse=True)
    items = []
    for r in recs[:limit]:
        ts = r.get("ts")
        items.append({
            "sid": r.get("sid"),
            "ended_at": (time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))
                         if isinstance(ts, (int, float)) else None),
            "ts": ts,
            "duration_s": r.get("duration_s"),
            "level": r.get("level"),
            "p": r.get("p"),
            "face_frames": r.get("face_frames"),
            "generated": r.get("generated"),
            "first_alarm_ms": r.get("first_alarm_ms"),
            "grades": r.get("grades") or {"0": 0, "1": 0, "2": 0},
            "degraded_ratio": r.get("degraded_ratio"),
            "heavy_ratio": r.get("heavy_ratio"),
            "mild_ratio": r.get("mild_ratio"),
            # 2026-12-09 18:10 起才有（老行是 None，页面按「—」显示）：
            # reason 是关会话时那一瞬的单值原因，gen_* 是"补丁里有没有脸"的分子分母。
            "reason": r.get("reason"),
            "gen_calls": r.get("gen_calls"),
            "gen_gate_noface": r.get("gen_gate_noface"),
            "patch_px_median": r.get("patch_px_median"),
            "no_face_upstream": r.get("no_face_upstream"),
            # 5号 18:44：`frame_misalign` 直通（老行是 None，页面当 false 读）。
            "frame_misalign": r.get("frame_misalign"),
            # 2号 18:02：2102 的两种成因分开看 —— tiny 是 no_face_upstream 的子集，
            # 「total - tiny」才是"补丁够大、上游仍认不出脸"的那部分。
            "no_face_upstream_tiny": r.get("no_face_upstream_tiny"),
            "silent_skips": r.get("silent_skips"),
            # 2号 18:02：账本保持平铺，不套 counters。这两个是补上"从没落过盘"的那两个计数，
            # 有了它们，历史行也能算出"没结论率"和"脸太小率"，不用回读 live 快照。
            "faces_no_result": r.get("faces_no_result"),
            "small_face_frames": r.get("small_face_frames"),
        })
    return {"items": items, "total": len(recs),
            "note": "由 stats_ledger.jsonl 尾部聚合；grades/degraded_ratio 只有 2026-12-09 14:25 之后关闭的会话才有，reason/gen_calls/gen_gate_noface/patch_px_median 只有 17:15 之后的有，no_face_upstream 只有 17:40 之后的有，heavy_ratio/mild_ratio 只有 17:55 之后的有，faces_no_result/small_face_frames/no_face_upstream_tiny 只有 18:00 之后的有"}


@app.get("/api/kb")
async def kb(tags: str | None = Query(default=None)) -> dict:
    """防骗知识库（只读、免 token）。tags=a,b 按标签过滤，取交集。"""
    data = _load_kb()
    items = data.get("items") or []
    if tags:
        want = {t.strip().lower() for t in tags.split(",") if t.strip()}
        scored = []
        for it in items:
            have = {str(t).lower() for t in (it.get("tags") or [])}
            hit = want & have
            if hit:
                scored.append((len(hit), it))
        # 命中标签多的排前面；同分保持文件顺序（稳定排序）
        scored.sort(key=lambda x: -x[0])
        items = [it for _n, it in scored][:3]   # 2号：折叠区最多三条
    # 2026-12-09 13:50：补 kb_version。5号 首页/统计页要从 /api/kb 读版本号，
    # 而它原先只回 items/updated_at，于是页面那行版本号永远是空。
    # 口径与 /api/qa/health 的 kb_version 一致（同一份数据的同一字段），
    # 让 2号 不用再决定"版本只从哪取"——两处都是真值，取哪个都行。
    return {"items": items, "updated_at": data.get("updated_at"),
            "kb_version": data.get("version") or (data.get("updated_at") or "")[:10] or "—",
            **({"note": data["note"]} if data.get("note") else {})}


# ---------------------------------------------------------------- 防骗问答门面
# 2号 18:40 定案：保留 /api/qa/* 当门面、/api/kb 当数据源；agent 先给固定答案 + 出处
# id（不接模型，页面标「演示态」）。形状对齐 界面\web\monitor-live.js:5944 起。

from server.core import qa_faq  # noqa: E402
from server.core import qa_llm  # noqa: E402


@app.get("/api/qa/health")
async def qa_health() -> dict:
    data = _load_kb()
    items = data.get("items") or []
    layers: dict[str, dict] = {}
    for it in items:
        key, name = qa_faq.layer_of(it)
        row = layers.setdefault(key, {"layer": key, "name": name, "count": 0})
        row["count"] += 1
    return {
        "ok": True,
        "kb_items": len(items),
        "kb_version": data.get("version") or (data.get("updated_at") or "")[:10] or "—",
        "counts": {"cards": len(items), "laws": 0, "eval_questions": 0},
        "layers": sorted(layers.values(), key=lambda r: (-r["count"], r["layer"])),
        "agent": {"mode": "llm" if qa_llm.shared().available else "local",
                  "model": qa_llm.shared().cfg.model if qa_llm.shared().available else "",
                  "demo": True},
        "llm": {**qa_llm.shared().snapshot(),
                "last_error": qa_llm.shared().last_error or qa_llm.shared().disabled_reason},
    }


@app.get("/api/qa/suggestions")
async def qa_suggestions(limit: int = 10) -> dict:
    """常问 chip：优先用卡片里的"骗子原话"（example），比标题更像真人会说的一句。"""
    data = _load_kb()
    items = data.get("items") or []
    out = []
    for it in items:
        layer, name = qa_faq.layer_of(it)
        q = str(it.get("example") or it.get("title") or "").strip()
        if q:
            out.append({"question": q, "layer": name, "card_id": it.get("id"), "layer_key": layer})
    return {"items": out[: max(1, int(limit or 10))], "updated_at": data.get("updated_at")}


@app.post("/api/qa/agent")
async def qa_agent(body: dict = Body(...)) -> dict:
    """固定答案问答：关键词命中知识卡就回卡片，没命中就如实说"未命中"。"""
    t0 = time.perf_counter()
    question = str(body.get("question") or "").strip()
    data = _load_kb()
    items = data.get("items") or []
    if not question:
        return {"ok": False, "code": "EMPTY_QUESTION", "msg": "问题不能为空",
                "answer_short": "", "answer_body": "", "risk_flags": ["not_found"],
                "confidence": 0.0, "sources": [], "steps": [], "related_queries": [],
                "agent": {"mode": "local", "model": "", "demo": True}}
    ms = int((time.perf_counter() - t0) * 1000)
    payload = qa_faq.answer_payload(items, question, ms)
    payload["ok"] = True
    payload["question"] = question

    # 知识库没这张卡时，用大模型兜一句人话（有 key 才调；没 key 保持"未命中"）。
    # 放在知识库之后、且**只兜 not_found**，是为了让能溯源的答案永远优先。
    llm = qa_llm.shared()
    if "not_found" in (payload.get("risk_flags") or []) and llm.available:
        try:
            res = await asyncio.wait_for(asyncio.to_thread(llm.answer, question), timeout=9.0)
        except (asyncio.TimeoutError, Exception):  # noqa: B014 - 兜底层不能拖垮答题
            res = {"ok": False, "error": "timeout_or_error"}
        if res.get("ok"):
            level = str(res.get("level") or "none")
            payload["answer_short"] = res["answer_short"] or payload["answer_short"]
            payload["answer_body"] = res["answer_body"] or payload["answer_body"]
            payload["risk_flags"] = {"danger": ["scam"], "warn": ["suspicious"]}.get(level, [])
            payload["confidence"] = {"danger": 0.82, "warn": 0.66}.get(level, 0.55)
            payload["sources"] = [f"模型 · {llm.cfg.model}", "DualGuard 防骗知识库"]
            payload["notice"] = qa_llm.NOTICE_LLM
            payload["agent"] = {"mode": "llm", "model": llm.cfg.model, "demo": True, "level": level}
            payload["latency_ms"] = int((time.perf_counter() - t0) * 1000)
    return payload



# ------------------------------------------------------------------ 桌宠事件
# 桌宠（麦克风 + VAD + ASR + 诈骗三层）跑在用户机器的桌宠进程里。它把 PetEvent
# POST 到这里，前端只订阅 8000——桌宠重启不影响前端，前端也不用认识两个端口。
# 音频不经过这里（留在桌宠进程内存里），这里只有结论。

from server.core.pet_hub import PetHub  # noqa: E402

PET = PetHub()
PET_VIEWERS: set[WebSocket] = set()
PET_IP_COUNT: dict[str, int] = {}


@app.post("/api/pet/event")
async def pet_event(body: dict = Body(...)) -> dict:
    """桌宠推一条事件（幂等：重复推同一条只是又记一条历史）。"""
    rec = PET.update(body)
    if PET_VIEWERS:
        text = json.dumps({"type": "pet", **rec}, ensure_ascii=False)
        for ws in list(PET_VIEWERS):
            try:
                await ws.send_text(text)
            except Exception:  # noqa: BLE001
                PET_VIEWERS.discard(ws)
    return {"ok": True, "received_at": rec["received_at"]}


def _face_level() -> str:
    """活跃人脸会话的最高级别（high > grey > low），没有活跃会话返回空串。

    桌宠球要跟实时监控判定卡的颜色对齐：人脸报红(high)球就红、人脸灰(grey)球就黄。
    这里只读每个活跃 Session 的 `_last_fused.level`（Fuser 最近一帧的结论），
    不调 summary()——summary 会重算 reason/counters，球每 3 秒轮询一次，
    会话多的时候会白烧 CPU。
    """
    best = ""
    for s in LIVE.values():
        lv = str((getattr(s, "_last_fused", None) or {}).get("level") or "")
        if lv == "high":
            return "high"
        if lv == "grey":
            best = "grey"
        elif lv == "low" and not best:
            best = "low"
    return best


@app.get("/api/pet/state")
async def pet_state() -> dict:
    """最新一份（含 age_s / stale）。前端轮询也够用，2 秒一次不会有压力。"""
    out = PET.snapshot()
    fl = _face_level()
    if fl:
        out["face_level"] = fl
    return out


@app.get("/api/pet/history")
async def pet_history(n: int = 20) -> dict:
    """桌宠识别事件的存根（历史回看页和「导出 txt」都读这里）。

    2026-12-13 16:0x：除 `items` 再回 `cap` / `dropped` / `total`。
    缓存是环形的（默认 200 条），只回 items 的话页面会拿 `items.length`
    冒充"共 N 条"，长会话导出会静默丢掉老记录而不自知。
    """
    items = PET.history(n)
    return {
        "items": items,
        "cap": PET.history_cap,
        "dropped": PET.history_dropped,
        "total": len(items) + PET.history_dropped,
    }


# ------------------------------------------------------------------ 桌宠设置
# 契约见 设计与开发文档\04-接口与实现\47-桌宠设置接口.md（5号 16:25 定死字段与鉴权）。
# 生效链路：服务端只负责"存 + 回真值"，球每 3 秒读同一份文件（5号 16:08 拍板：
# 球只读不写）。这样球重启、页面刷新、托盘改开关，都落到同一份 JSON 上。

from server.core import pet_settings  # noqa: E402


@app.get("/api/pet/settings")
async def pet_settings_get() -> dict:
    """免 token：页面首屏就要读。文件不存在时回默认值并顺手落盘。"""
    return pet_settings.load()


@app.put("/api/pet/settings")
async def pet_settings_put(body: dict = Body(...)) -> dict:
    """整对象覆盖（页面永远发全量）。越界回 400，不静默吞。"""
    obj, err = pet_settings.validate_strict(body)
    if err:
        return JSONResponse({"ok": False, "code": "BAD_SETTINGS", "msg": err,
                             "settings": obj}, status_code=400)
    try:
        pet_settings.save(obj)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"ok": False, "code": "SAVE_FAILED",
                             "msg": f"落盘失败：{type(e).__name__}: {e}"}, status_code=500)
    applied = dict(obj)
    applied["applied_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    applied["ball_px"] = pet_settings.BALL_PX.get(obj["ball_scale"])
    return applied


@app.get("/api/pet/consent")
async def pet_consent_get() -> dict:
    """麦克风授权状态（数据源就是本机 consent.json 里的 mic 段）。"""
    from client import consent as consent_mod

    return {"granted": consent_mod.is_mic_accepted(),
            "granted_at": consent_mod.mic_accepted_at() or None,
            "scope": "mic",
            "version": consent_mod.MIC_CONSENT_VERSION}


@app.post("/api/pet/consent")
async def pet_consent_post() -> dict:
    """同意麦克风授权（5号 2026-12-09 12:33 要的：页面「同意授权」原来会 405）。

    与 `DELETE` 对称：写的是 `consent.json` 里的 `mic` 段，不动"上传会议画面"那套授权
    （两套版本号分开，改一套不逼用户重签另一套 —— 见 client/consent.py）。
    """
    from client import consent as consent_mod

    try:
        consent_mod.save_mic_accepted({"source": "monitor-page"})
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"ok": False, "code": "SAVE_FAILED",
                             "msg": f"落盘失败：{type(e).__name__}: {e}"}, status_code=500)
    return {"granted": True,
            "granted_at": consent_mod.mic_accepted_at() or None,
            "scope": "mic",
            "version": consent_mod.MIC_CONSENT_VERSION}


@app.delete("/api/pet/consent")
async def pet_consent_delete() -> dict:
    """撤回麦克风授权（幂等：本来就没有也回 200）。"""
    from client import consent as consent_mod

    consent_mod.revoke_mic()
    return {"granted": False}


@app.websocket("/ws/pet")
async def ws_pet(ws: WebSocket, token: str = Query(default="")) -> None:
    """桌宠事件订阅：连上先收 hello + latest，之后每条事件推一次。"""
    client_ip = ws.client.host if ws.client else "?"
    if not _authorized(ws):
        await ws.close(code=4401, reason="bad token")
        return
    if PET_IP_COUNT.get(client_ip, 0) >= 2:
        await ws.close(code=4429, reason="too many pet viewers from this ip")
        return
    await ws.accept()
    PET_VIEWERS.add(ws)
    PET_IP_COUNT[client_ip] = PET_IP_COUNT.get(client_ip, 0) + 1
    try:
        await ws.send_text(json.dumps({
            "type": "hello", "protocol": PROTOCOL_VERSION,
            "statuses": ["idle", "listening", "thinking", "alert", "educate", "error"],
            "viewers": len(PET_VIEWERS),
        }, ensure_ascii=False))
        # 先给一份最新的：桌宠可能安静很久，"待机"本身也是有效状态
        await ws.send_text(json.dumps({"type": "pet", **PET.snapshot()},
                                      ensure_ascii=False))
        while True:
            msg = await ws.receive()
            if msg.get("type") == "websocket.disconnect":
                break
            # 只读订阅：收到什么都不处理
    except WebSocketDisconnect:
        pass
    except Exception as e:  # noqa: BLE001
        print(f"[pet] ws error {client_ip}: {type(e).__name__}: {e}")
    finally:
        PET_VIEWERS.discard(ws)
        PET_IP_COUNT[client_ip] = max(0, PET_IP_COUNT.get(client_ip, 1) - 1)


# ------------------------------------------------------------------ 活体 REST
# 浏览器够不到 /ws/session 的私有帧通道，所以把三件套以 REST 透传；
# 上游的 X-API-Key 由服务端注入，前端永远不接触密钥。

def _lv_data(gate: LivenessGate) -> dict:
    d = gate.status()
    d["action_names"] = [ACTION_NAMES.get(a, a) for a in d.get("actions") or []]
    d["flash_pattern"] = []      # 按需求已关闭闪光校验，字段保留以稳住前端解析
    return d


def _upstream_business_code(err: str) -> str:
    """从 "code=1001 xxx" 里取上游业务码；不是业务错误返回空串。

    业务码（1xxx）说明请求到了上游、只是被判定不合规，值得让客户端改一版
    重试；只有连不上/5xx 才算 2106。把两者混成一个码，排查时看不出区别。
    """
    idx = err.find("code=")
    if idx < 0:
        return ""
    digits = ""
    for ch in err[idx + 5:]:
        if ch.isdigit():
            digits += ch
        else:
            break
    return digits if digits.startswith("1") else ""


@app.post("/api/liveness/challenge")
async def lv_challenge() -> dict:
    gate = make_liveness_gate()
    res = await asyncio.to_thread(gate.start)
    if res.get("error"):
        return {"ok": False, "code": 2106, "msg": str(res["error"]), "data": _lv_data(gate)}
    cid = str(gate.st.challenge_id or "")
    if cid:
        LV_GATES[cid] = gate
        # 只留最近 20 个挑战，避免提示"过期了"之前先吃满内存
        for old in list(LV_GATES)[:-20]:
            LV_GATES.pop(old, None)
    return {"ok": True, "code": 0, "msg": "", "data": _lv_data(gate)}


@app.post("/api/liveness/segment")
async def lv_segment(body: dict = Body(...)) -> dict:
    cid = str(body.get("challenge_id") or "")
    gate = LV_GATES.get(cid)
    if gate is None:
        return {"ok": False, "code": 2105, "msg": "挑战不存在或已过期，请重新发起", "data": {}}
    frames = [str(f) for f in (body.get("frames") or []) if isinstance(f, str) and f]
    res = await asyncio.to_thread(gate.segment, int(body.get("index", 0)),
                                 str(body.get("action") or ""), frames)
    err = str(res.get("error") or "")
    if "段序不符" in err:
        return {"ok": False, "code": 2104, "msg": err, "data": _lv_data(gate)}
    if err:
        if _upstream_business_code(err):
            # 上游听懂了但拒了这一次（例如空帧、段内容不合规）：挑战还活着，
            # 让前端按提示重发，别把一次参数错误当成服务不可用。
            gate.st.status = "running"
            gate.st.passed = None
            return {"ok": False, "code": 2103, "retry": True, "msg": err,
                    "data": _lv_data(gate)}
        LV_GATES.pop(cid, None)
        return {"ok": False, "code": 2106, "msg": err, "data": _lv_data(gate)}
    data = _lv_data(gate)
    if gate.st.status != "running":      # 已结算：通过或失败
        LV_GATES.pop(cid, None)
        return {"ok": bool(gate.st.passed), "code": 0 if gate.st.passed else 2103,
                "msg": gate.st.reason or "", "data": data}
    if not res.get("ok"):
        # 本段没做到：200 + 2103 + retry，前端当"引导重做"，不是异常
        return {"ok": False, "code": 2103, "retry": True,
                "msg": res.get("reason") or "本段未通过，请重做", "data": data}
    return {"ok": True, "code": 0, "msg": res.get("reason") or "", "data": data}


@app.post("/api/liveness")
async def lv_finalize(body: dict = Body(...)) -> dict:
    cid = str(body.get("challenge_id") or "")
    gate = LV_GATES.get(cid)
    if gate is None:
        return {"ok": False, "code": 2105, "msg": "挑战不存在或已过期，请重新发起", "data": {}}
    res = await asyncio.to_thread(gate.finalize)
    err = str(res.get("error") or "")
    if err and _upstream_business_code(err):
        # 例如"还没提交过任何帧"：上游拒了但挑战没死，让前端继续做动作
        gate.st.status = "running"
        gate.st.passed = None
        return {"ok": False, "code": 2103, "retry": True, "msg": err, "data": _lv_data(gate)}
    LV_GATES.pop(cid, None)
    if err:
        return {"ok": False, "code": 2106, "msg": err, "data": _lv_data(gate)}
    return {"ok": bool(gate.st.passed), "code": 0 if gate.st.passed else 2103,
            "msg": gate.st.reason or "", "data": _lv_data(gate)}


@app.get("/api/liveness/status")
async def lv_status(challenge_id: str = Query(default="")) -> dict:
    gate = LV_GATES.get(challenge_id)
    if gate is None:
        return {"ok": False, "code": 2105, "msg": "挑战不存在或已过期", "data": {}}
    d = _lv_data(gate)
    return {"ok": True, "code": 0, "msg": "", "data": d}


# ------------------------------------------------------------------ 只读订阅

@app.websocket("/ws/view")
async def ws_view(ws: WebSocket, token: str = Query(default=""),
                  sid: str = Query(default="")) -> None:
    """只读订阅：前台面板用。不建 Session、不收上行帧、不改任何状态。"""
    client_ip = ws.client.host if ws.client else "?"
    if not _authorized(ws):
        await ws.close(code=4401, reason="bad token")
        return
    if VIEW_IP_COUNT[client_ip] >= 2:
        await ws.close(code=4429, reason="too many viewers from this ip")
        return
    await ws.accept()
    VIEWERS.add(ws)
    VIEW_IP_COUNT[client_ip] += 1
    sids = [s for s in LIVE if not sid or s == sid]
    try:
        await ws.send_text(json.dumps({
            "type": "hello", "protocol": PROTOCOL_VERSION, "sids": sids,
            "face_backend": FACE.analyzer.name,
            "audio_recheck_backend": AUDIO_RECHECK_BACKEND.name,
            "demo": DEMO, "viewers": len(VIEWERS),
        }, ensure_ascii=False))
        # 补发每个会话的最后一帧：否则新开的面板要等下一帧才有数。
        # **只发给这个新连上的 ws**——早先这里走的是 `_broadcast_frame`，等于
        # 每来一个新面板就把"最后一帧"再群发一遍给所有面板，老面板看到的是
        # 一条和上一条完全相同的消息（2号 报的"重复帧"就是这个）。
        for s in sids:
            last = LAST_REPLY.get(s)
            if not last:
                continue
            try:
                obj = json.loads(last)
            except (ValueError, TypeError):
                continue
            # 登记为已发：新面板刚拿到这份内容，不该立刻又被广播一遍
            VIEW_FILTER.touch(s, obj, time.monotonic())
            obj["type"] = "frame"
            obj["sid"] = s
            try:
                await ws.send_text(json.dumps(obj, ensure_ascii=False))
            except Exception:  # noqa: BLE001
                break
        while True:
            msg = await ws.receive()
            if msg.get("type") == "websocket.disconnect":
                break
            # 只读：收到什么都不处理。允许发 ping 文本但你不会有回应。
    except WebSocketDisconnect:
        pass
    except Exception as e:  # noqa: BLE001
        print(f"[view] error {client_ip}: {type(e).__name__}: {e}")
    finally:
        VIEWERS.discard(ws)
        VIEW_IP_COUNT[client_ip] = max(0, VIEW_IP_COUNT[client_ip] - 1)


def _authorized(ws: WebSocket) -> bool:
    tok = ws.query_params.get("token", "")
    if not tok:
        auth = ws.headers.get("authorization", "")
        tok = auth[7:] if auth.lower().startswith("bearer ") else ""
    return tok == TOKEN


@app.websocket("/ws/session")
async def ws_session(ws: WebSocket, token: str = Query(default="")) -> None:
    client_ip = ws.client.host if ws.client else "?"
    if not _authorized(ws):
        await ws.close(code=4401, reason="bad token")
        return
    if IP_COUNT[client_ip] >= int(LIMITS.get("max_sessions_per_ip", 2)):
        await ws.close(code=4429, reason="too many sessions from this ip")
        return

    await ws.accept()
    # 整脸生成轴是 1.2 GB ONNX，首次加载 12-12 实测 2.7 s，而本函数是单线程事件循环，
    # 同步加载会让同机采集端的握手超时（第五轮实测 87 次）。已加载时 autoload 只回读。
    try:
        from server.core.face import generated_head as _gh
        if not _gh.loaded():
            await asyncio.to_thread(
                _gh.autoload,
                (os.getenv("SHENYING_GENERATED_AXIS") or "enforce").strip().lower())
    except Exception as exc:                     # noqa: BLE001
        _say(f"[session] 生成轴预加载失败：{type(exc).__name__}: {exc}")
    sid = f"{client_ip}-{int(time.time())}-{len(LIVE)}"
    _recheck = make_rechecker()
    _audio_recheck = make_audio_rechecker()
    # 让复核器知道自己是哪个会话的：客户端断线重连后，上一段画面跑完的结果
    # 会带着旧 sid 回来，必须丢掉（B-4 验收第 4 条）。
    if _recheck is not None and hasattr(_recheck, "set_session"):
        _recheck.set_session(sid)
    if _audio_recheck is not None and hasattr(_audio_recheck, "set_session"):
        _audio_recheck.set_session(sid)
    ses = Session(
        sid,
        make_chain(),          # recheck 档需要每会话独立（绑定自己的复核器）
        FUSION_CFG,
        demo=DEMO,
        recheck=_recheck,
        audio_recheck=_audio_recheck,
        liveness=make_liveness_gate(),
    )
    LIVE[sid] = ses
    IP_COUNT[client_ip] += 1
    print(f"[session] open {sid}")
    await _broadcast_session("open", sid, _public_session(ses))

    await ws.send_text(
        json.dumps(
            {
                "type": "hello",
                "sid": sid,
                "protocol": PROTOCOL_VERSION,
                "face_backend": ses.chain.analyzer.name,
                "face_available": ses.chain.available,
                "recheck_backend": RECHECK_BACKEND.name,
                "recheck_available": bool(RECHECK_BACKEND.available),
                "audio_recheck_backend": AUDIO_RECHECK_BACKEND.name,
                "audio_recheck_available": bool(AUDIO_RECHECK_BACKEND.available),
                "liveness_backend": LIVENESS_BACKEND.name,
                "liveness_available": bool(LIVENESS_BACKEND.available),
                "demo": DEMO,
            },
            ensure_ascii=False,
        )
    )

    try:
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                break
            data = msg.get("bytes")
            if data is None:
                text = msg.get("text") or ""
                if text:  # 允许 JSON 文本控制消息，转发为 CONFIG
                    try:
                        meta = json.loads(text)
                    except json.JSONDecodeError:
                        continue
                    if meta.get("type") == "bye":
                        break
                    await ses.handle(Frame(mtype=MsgType.CONFIG, seq=0, t_ms=0, meta=meta))
                continue
            try:
                frm = Frame.from_bytes(data)
            except Exception as e:  # noqa: BLE001
                await ws.send_text(score_message(seq=-1, t_ms=0, error=f"帧解析失败：{e}"))
                continue
            reply = await ses.handle(frm)
            if reply is not None:
                LAST_REPLY[sid] = reply
                await ws.send_text(reply)
                await _broadcast_frame(sid, reply)
    except WebSocketDisconnect:
        pass
    except Exception as e:  # noqa: BLE001
        print(f"[session] error {sid}: {type(e).__name__}: {e}")
    finally:
        LIVE.pop(sid, None)
        IP_COUNT[client_ip] = max(0, IP_COUNT[client_ip] - 1)
        try:
            ses.close()  # 有状态人脸后端要清时序窗口，别让下一场吃到上一场的帧
        except Exception:  # noqa: BLE001
            pass
        snap = ses.summary()
        _record_session_close(ses, sid)   # 先记账：LAST_REPLY 下面就要 pop 掉了
        # 2026-12-09 18:45：recent 也要过对外收口（去 first_frame_high_ms、补 counters/level），
        # 否则"关掉的会话"和"活着的会话"字段形状不一致，页面得写两套读法。
        snap = _public_fields(snap)
        RECENT.append(snap)
        print(f"[session] close {sid} {json.dumps(snap, ensure_ascii=False)}")
        LAST_REPLY.pop(sid, None)
        VIEW_FILTER.forget(sid)
        await _broadcast_session("close", sid, snap)
        del RECENT[:-50]


# ---------------------------------------------------------------------------
# 静态前端托管（界面 web + ui）。必须挂在所有 API/WS 路由之后，否则
# 挂到 "/" 的 StaticFiles 会吞掉 /api/* 与 /ws/*。源码模式从项目根的
# 界面 读；打包模式从 _MEIPASS 里的 web/ ui/ 读。
# ---------------------------------------------------------------------------
def _webui_dirs() -> tuple[Path, Path]:
    if getattr(sys, "frozen", False):
        mei = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
        return mei / "web", mei / "ui"
    proj = ROOT.parent  # 项目根（界面 与 程序 同级）
    return proj / "界面" / "web", proj / "界面" / "ui"


_WEB_DIR, _UI_DIR = _webui_dirs()
if _UI_DIR.is_dir():
    app.mount("/ui", StaticFiles(directory=str(_UI_DIR), html=True), name="webui-ui")

# **默认不托管页面，8000 只做 API（/api/*、/ws/*）。**
# 5号 2026-12-08 13:45 声明：前端统一由他的 8011 预览服务提供；
# 8000 上再开一份页面（不管是 exe 里 265KB 的早期登录页，还是源码模式读到的
# 界面\web）只会让人看错版本。要临时在源码模式下看页面，
# 显式 set SHENYING_SERVE_WEB=1 再起服务。
_SERVE_WEB = os.environ.get("SHENYING_SERVE_WEB", "") not in ("", "0", "false", "False")
if _SERVE_WEB and not getattr(sys, "frozen", False) and _WEB_DIR.is_dir():
    app.mount("/", StaticFiles(directory=str(_WEB_DIR), html=True), name="webui")
else:

    @app.get("/", include_in_schema=False)
    def _root_hint() -> JSONResponse:
        return JSONResponse({
            "ok": True,
            "service": "声影鉴真 · 后端 API（本端口只提供 /api/* 与 /ws/*）",
            "frontend": "http://127.0.0.1:8011/index.html",
            "note": "前端页面由 5号 的静态预览服务托管（8011），本进程不提供页面",
        })

    @app.get("/index.html", include_in_schema=False)
    async def _no_page() -> JSONResponse:  # noqa: D401
        return JSONResponse(
            {"ok": False, "error": "本端口不再提供页面",
             "frontend": "http://127.0.0.1:8011/index.html"}, status_code=404)

    @app.get("/monitor.html", include_in_schema=False)
    async def _no_page2() -> JSONResponse:
        return JSONResponse(
            {"ok": False, "error": "本端口不再提供页面",
             "frontend": "http://127.0.0.1:8011/index.html"}, status_code=404)

