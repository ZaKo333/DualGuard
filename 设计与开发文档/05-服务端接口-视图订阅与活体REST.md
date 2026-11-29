# 服务端接口补充：`/ws/view` 只读订阅 · 活体 REST · 统一鉴权

> 版本 v0.2 · 2026-11-29 · 归属：我们的服务端（8000）
> **状态：已落地并自测通过**（`server/api/main.py`，进程 11:1x 重启）。三处笔误已按隔壁意见改成 `t` / `audio_recheck_backend` / `hits`+`need_hits`+`rounds`。
> 与 `04-前端接口文档.md` 的关系：04 是前端视角的契约；本文是**服务端实现规格**，冲突时以本文为准并回写 04。

### 0.1 自测结果（2026-11-29）

| 项 | 结果 |
|---|---|
| `GET /api/sessions` 无令牌 | **401** `{"ok":false,"code":"UNAUTHORIZED"}` |
| `GET /healthz` 无令牌 | **200**（白名单） |
| `GET /api/sessions` / `/api/model-info` 带令牌 | 200 |
| `WS /ws/view` | `hello` + 12s 内镜像 **188 帧**，帧体与 `/ws/session` 同构 |
| `POST /api/liveness/challenge` | 200，`actions` 随机、`flash_pattern: []`、`action_names` 已翻译 |
| 段序错 / 空帧 / 挑战不存在 | **2104** / **2103+retry** / **2105** |

> 实现上额外做了一件事：复核器原本拿上行 ROI 原图调 GenD，ROI 里人脸只有 ~68px，上游一律回 `code=2102 未检测到人脸`（`runs=8, ok=0`）。现在服务端在送复核前用 YuNet 自己裁一次正脸（优先用客户端 `face_box`），实测 `runs=6, ok=6, p50≈1.4s`。**前端如果已经裁过脸，不要指望服务端再裁一次**——那样会裁成"脸中脸"。

---

## 0. 通用约定

| 项 | 规定 |
|---|---|
| 基址 | `http://127.0.0.1:8000` |
| 鉴权 | 所有 REST 走请求头 `Authorization: Bearer <token>`，或 `X-API-Key: <token>`；WS 走 query `?token=<token>`（保持与 `/ws/session` 一致） |
| 鉴权失败 | HTTP `401` + `{"ok":false,"code":"UNAUTHORIZED","msg":"..."}`；WS 关闭码 `4401` |
| 超额 | 单 IP 只读订阅上限 2 → HTTP `429` / WS 关闭码 `4429` |
| 错误结构 | 一律 `{"ok":false,"code":"<机器可读>","msg":"<中文可读>","detail":{...}}`，**不再出现 HTTP 200 + 空结果**这种隐蔽失败 |
| 时间 | 帧时间戳字段名是 **`t`**（不是 `t_ms`），单位毫秒（epoch）。与 `/ws/session` 下行同名字段保持一致，否则前端要写两套解析；要改必须两条通道同批改。`age_s` 为距生成时刻的秒数 |
| 空值语义 | 判不了 = `null`，**永远不是 0**。前端必须显式处理 `null` |

---

## 1. `WS /ws/view` 只读订阅

给外部面板拉"实时画面 + 分数 + 状态流"。**只读**：不接受任何上行帧，不建 `Session`，不改 `Session` 内部状态。

### 1.1 连接

```
ws://127.0.0.1:8000/ws/view?token=<token>[&sid=<会话id>]
```

- `sid` 省略时订阅**全部**活跃会话。
- 连接成功 → 先收 `hello`，随后每个匹配会话**各补发一条最新帧快照**，之后按产出推送。

### 1.2 消息：`hello`

```json
{"type":"hello","protocol":"0.2","sids":["127.0.0.1-1795853170-1"],
 "face_backend":"recheck","audio_recheck_backend":"remote","demo":false,"viewers":1}
```

### 1.3 消息：`frame`（与 `/ws/session` 下行 score **完全同构**）

```json
{"type":"frame","sid":"...","seq":1234,"t":1795853170123,
 "face":{"p_fake":0.42,"backend":"recheck","note":"复核 ai · 1.2s 前 · 8 帧",
         "quality":{"grade":0,"name":"清晰","factor":1.0,"face_px":210},
         "frame_idx":88},
 "audio":{"p_fake":0.81,"level_dbfs":-38.2,"note":"..."},
 "fused":{"state":"ok","ema":0.63,"level":"grey","basis":["face"],
          "single_modal":true,"single_modal_factor":0.9,
          "discounted":0.567,"hits":2,"need_hits":3,"votes":12,
          "rounds":{"face":12,"audio":null}},
 "recheck":{"p_fake":0.42,"verdict":"human","frames":8,"latency_ms":957.0,"age_s":1.2,
            "round_id":12,"valid":true}}
```

**新增字段（相对 04 文档）**，都是为了让前端能解释"为什么分数看起来被压了"：

| 字段 | 含义 |
|---|---|
| `fused.single_modal_factor` | 单模态折扣系数（当前固定 `0.9`） |
| `fused.discounted` | 折扣后实际用于判定的值 = `ema × 0.9`（单模态时） |
| `audio.p_fake` | **模型原始输出**，未折扣 |
| `fused.hits` / `fused.need_hits` | **连续过阈帧数**与所需帧数（原字段，保留）——"累计中"进度条画这个 |
| `fused.votes` / `fused.rounds` | 已投票次数与最近一票的两路轮次号（新增）；`rounds` 是复核轮次，**不要拿它替代 `hits`**，两者语义不同 |
| `recheck.round_id` / `valid` | 第几轮复核、该轮是否拿到有效分（`valid=false` 表示 403/超时/上游异常） |

> 前端展示铁律：**原始分和判定分必须同时可见**。只显示 `0.8993` 会让人以为模型只敢给 0.9；只显示 `0.9992` 又会让人以为已经判定了。

### 1.4 消息：`session`

```json
{"type":"session","event":"open","sid":"...","summary":{...}}
{"type":"session","event":"close","sid":"...","summary":{"duration_s":812.4,"faces_done":3120,
 "face_fps":11.6,"kbps_in":903.2,"audio_kbps":64.7,"latency_p50_ms":13.0,
 "grades":{"0":2900,"1":210,"2":10},"grade_skipped":12,"small_face_frames":40,
 "degraded_ratio":0.069,"contract_errors":0,"recheck":{"runs":270,"ok":268,"invalid":2,
 "timeouts":0},"audio_recheck":{"runs":120,"ok":115,"invalid":5,"silent_skips":30}}}
```

### 1.5 实现约束（给实现者的三条）

1. 维护一个 `set[WebSocket]`，在**向采集端 `send_text(score_message(...))` 的那一处**把同一字符串广播出去——不要复制一份消息构造逻辑，否则两条通道迟早不一致。
2. 广播用 `asyncio.gather(..., return_exceptions=True)` 并剔除断开的连接；**任何 viewer 的异常都不允许影响主会话**。
3. 只读连接不参与 `max_sessions_per_ip` 的主会话计数，但要有自己的限流（单 IP 2 个）。

---

## 2. 活体 REST（浏览器够不到 WS 私有帧）

**服务端注入 `X-API-Key`，前端永不接触 key。**

| 方法 | 路径 | 请求 | 返回 `data` |
|---|---|---|---|
| POST | `/api/liveness/challenge` | `{}` | `{challenge_id, actions:["mouth","turn_left","turn_right"], action_names:["张嘴","向左转头","向右转头"], flash_pattern:[], next_index:0, timeout_s:120}` |
| POST | `/api/liveness/segment` | `{challenge_id, index, action, frames:["<base64 jpeg>", ...]}` | `{ok:true, detected:true\|false, done:false, next_index, next_action, reason}` |
| POST | `/api/liveness` | `{challenge_id, finalize:true}` | `{passed:true\|false, score, reason, elapsed_s}` |
| GET | `/api/liveness/status?challenge_id=` | — | `{status:"none\|running\|passed\|failed", actions, next_index, passed, reason}` |

### 2.1 错误语义（引导重做，不是异常）

- 动作没做到：**HTTP 200** + `{"ok":false,"code":2103,"msg":"未检测到「张嘴」动作…","data":{"index":0,"action":"mouth","retry":true}}`
- 段序错：`{"ok":false,"code":2104,"msg":"段序不符，应提交 index=1"}`
- 挑战过期/不存在：`{"ok":false,"code":2105,"msg":"挑战不存在或已过期，请重新开始"}`
- 上游不可达：**HTTP 503** + `code=2106`（与"你长得不像本人"必须区分开）

> 铁律：`passed=false` 只表示"没通过活体"，**不是**"判定为 AI 换脸"。两件事在 UI 上必须分开说。

### 2.2 清理

`challenge_id` 在 `finalize`、超时（默认 120s）、或显式 `DELETE` 后销毁。**不维护每帧状态机**——活体是一次性准入闸。

---

## 3. 统一鉴权中间件

```
Authorization: Bearer <token>  或  X-API-Key: <token>
```

- 令牌来源：环境变量 `SHENYING_TOKEN`（与 `/ws/session` 共用同一个）。
- 白名单：`GET /healthz` 免鉴权（供反代探活），其余一律校验。
- 开启顺序：默认 `127.0.0.1` 绑定 + 鉴权开；改 `0.0.0.0` 前必须先确认鉴权生效，否则 `/api/sessions` 与判定接口就是全公开。
- 我们内部对 10091/10090 的调用由服务端注入各自的 key（`SHENYING_RECHECK_KEY` / `SHENYING_LIVENESS_KEY`），**两个 key 都不出现在任何返回体里**。

---

## 4. 联调自检清单（前端拿去用）

| 检查 | 期望 |
|---|---|
| 不带 token 请求 `/api/sessions` | `401 UNAUTHORIZED` |
| `/ws/view` 连上 | 先 `hello`，再逐会话补发最新 `frame` |
| 采集端开始推流 | `frame` 持续到达，`seq` 递增 |
| 判定为单模态 | `fused.single_modal=true`，`discounted` 与 `ema×0.9` 一致 |
| 活体动作没做到 | HTTP 200 + `code=2103` + `retry:true`，**不是** 500 |
| 活体服务停掉 | `503 code=2106`，鉴伪链路不受影响 |
| 关闭采集端 | `session event=close` 带完整 `summary` |
