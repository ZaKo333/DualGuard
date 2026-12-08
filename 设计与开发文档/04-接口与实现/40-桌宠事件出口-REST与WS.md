# 40 · 桌宠事件出口（REST + WS）

> 目标：`PetEvent` 不再只活在调试窗里。桌宠把事件推给服务端，前端（5号 的玻璃球）订阅 `ws://127.0.0.1:8000/ws/pet` 就能拿到状态。
> 一句话：**桌宠是生产者，服务端是信箱，前端是订阅者**——三者之间只靠这一份 JSON 通信。

## 一、形状（2号 的契约，逐字照抄）

```json
{
  "status": "idle|listening|thinking|alert|educate|error",
  "message": "≤24 字人话",
  "message_level": "info|warn|danger",
  "evidence": {"voice_p": 0.93, "scam_level": "danger", "asr_text": "…", "rounds": 2},
  "ts": 1796555850.82
}
```

服务端在写入时补两个字段，前端不要依赖它们做判断：
- `received_at`：服务端收到的时间（`ts` 是桌宠产生的，可能因时钟漂移偏差）
- `age_s` / `stale`：`/api/pet/state` 里派生，`age_s > 30` 时 `stale=true`、`status` 回落 `idle`、`message` 换成「暂时没在听」

## 二、三个端点

| 方法 | 路径 | 用途 |
|---|---|---|
| POST | `/api/pet/event` | 桌宠推一条（唯一写入口） |
| GET | `/api/pet/state` | 最新一份 + `age_s`/`stale`（前端懒人轮询也够用，2 秒一次无压力） |
| GET | `/api/pet/history?n=20` | 最近 n 条，排查用 |
| WS | `/ws/pet?token=…` | 连上先收 `{"type":"hello",…}` + 当前快照，之后每条事件推一条 `{"type":"pet", …}` |

鉴权与限流照 `/ws/view` 抄：令牌错 → 关闭码 `4401`；同 IP 超过 2 个订阅 → `4429`。

## 三、为什么桌宠侧要单独一层 `pet_publish.py`

前端要的是"最新状态"，不是"每一条"。所以：

- **队列容量 1**：桌宠连出三条（thinking→alert→listening），没发出去的那条被顶掉，只留最新。
  状态机本来也不需要中间态；`dropped` 会计数，方便判断"是不是推太快了"。
- **后台守护线程**发 HTTP：`publish()` 只做 `put_nowait`，永不阻塞。
  这一点在探针上是实测出来的——第一版想直接在 Qt 主线程里 `urlopen`，
  一次 200ms 超时就会让电平条卡住。
- **服务端没起也不炸**：`failed` 计数 + `last_error`，桌宠照常工作。

## 四、实测（`tools/probe_pet_endpoint.py`，7/7）

```
publish(listening) → kept=True
publish(alert)     → kept=True
publisher stats: {'sent': 2, 'dropped': 0, 'failed': 0}
GET /api/pet/state → status=alert, message=这段声音像是合成的, age_s=1.6
GET /api/pet/history → 5 条
WS → 收到 hello，随后收到 status=alert
```

`tools/test_pet_hub.py` **38/38**：写入口的非法 status 退回 `idle` 并留 `reason`、
历史按时间升序、订阅回调抛异常不影响别人、过期回落、`publish()` 非阻塞且只留最新、
后台线程能停、真的 POST 到本地 stub 且中文不乱码。

## 五、踩到的三个坑

1. **`parents[1]` 拿错了目录**：`server/core/pet_publish.py` 里 `HERE = parents[1]`
   指到 `server\`，于是 `secrets.bat` 找不到 → 令牌为空 → **HTTP 401**。
   正确是 `parents[2]`（`素材与源码\`）。这和 12-02 SPSL 基线那次 `parents[3]` 是同一类错误。
   现象很有迷惑性：`publish()` 返回 True（进了队列），失败只体现在 `stats.failed`。
2. **WS 只收两条就退出**：连上会先来 `hello` + 当前快照，按"收满 2 条 break"写就永远看不到事件。
   改成"读到出现 alert 为止"。
3. **`PetHub` 是模块级单例**：`PET = PetHub()` 放在 `main.py` 里，POST/GET/WS 三个入口共用。
   一开始担心"每个请求新建一个 hub 导致 state 永远是空"，查过代码确认不是——真因是上面第 1 条。

## 六、没做的

- **前端还没接**（5号 的玻璃球），现在只有 REST/WS 与命令行验证。
- **没有"事件过期清理"**：`history()` 是个 `deque(maxlen=50)`，长期运行不会涨内存，但也没有跨天归档。
- **没有鉴权分级**：任何持有 `SHENYING_TOKEN` 的进程都能推事件。桌宠与鉴真 exe 同机，暂按可信处理。
- **没做背压告警**：`dropped > 0` 只记数，没有"推太频繁"的提示。
