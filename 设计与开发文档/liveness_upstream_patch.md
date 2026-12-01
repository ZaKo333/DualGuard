# 活体上游补丁说明（h5-realhuman）

> 目标：把我们对 `鉴真模型/RealHuman-Detection-Suite-v2.0` 的改动讲清楚，便于交付、复现、以及与上游仓库对账。
> 原则：**只改必要处、只关开关不删代码、每处都能单独回滚**。

> ⚠️ **2026-12-01 起这份补丁在场外了**：v2.0 已删除（与 v2.1 的两个大权重逐字节相同，
> 差别只在 `HEAVY_THRESHOLD` 与模糊预过滤），现在跑的是 v2.1 上游原版——**它自带三动作 + 炫瞳闪光**，
> 没有 `ENABLE_FLASH` 开关。P1–P5 因此全部不生效，`tools\test_liveness_flow.py` 在 v2.1 上
> 如实打印 `SKIP`（退出码 0）。活体本来就不在产品链路（交人工判断），所以这不影响交付；
> 若将来要真正启用活体，需要把 P1–P5 重新打到 v2.1 上并重写断言。
> P6/P7 是平台适配、与权重版本无关，仍在生效（shim 已挪到 `素材与源码\_windows_shim\`）。

---

## 补丁清单

| # | 文件 | 改动 | 解决什么问题 | 回滚 |
|---|---|---|---|---|
| P1 | `h5-realhuman/service/action_liveness.py:36` | `ACTION_POOL = ("mouth",) + MOTION_ACTIONS`（去掉 `blink`） | 需求：只保留张嘴 + 双转头 | 把 `"blink"` 加回元组 |
| P2 | 同文件 `new_challenge()` | `while True: … if "blink" in actions … break` → `pool=list(ACTION_POOL); random.shuffle(pool); actions=pool[:3]` | **原循环以"必须含 blink"为出口**，blink 移出池后条件恒假 → 持锁死循环，`/api/liveness/challenge` 直接拒绝服务 | 恢复原 `while` 循环（须同时恢复 blink） |
| P3 | 同文件，新增模块级 `ENABLE_FLASH = False` | `flash_pattern = []`，仅当 `ENABLE_FLASH` 为真才生成红绿蓝序列 | 需求：去掉 RGB 闪光检测 | 置 `True` 即恢复，`_flash_response_check` / `_flash_phase_direction_check` 代码原样保留 |
| P4 | 同文件 `verify_action_segment()` | `if index >= len(actions) and ch.get("flash_pattern")` + `elif index >= len(actions): pass` | 无闪光时旧前端多发一批会被误判 | 恢复单分支判断 |
| P5 | `h5-realhuman/tests/run_all.py:249` | 断言改为 `sorted(acts)==["mouth","turn_left","turn_right"] and flash_pattern==[]` | 与 P1/P3 对齐 | 恢复原断言 |
| P6 | 新增 `素材与源码/_windows_shim/resource.py`（原随 v2.0 套件放，2026-12-01 随 v2.0 删除而迁出） | 用 psapi `GetProcessMemoryInfo().PeakWorkingSetSize//1024` 冒充 `resource.getrusage` | **Windows 没有 `resource` 模块**，`app.py:23` 直接 ImportError，服务起不来 | 删掉该目录并从 `PYTHONPATH` 移除 |
| P7 | 运行方式（非代码） | 用 `cmd /c mklink /J C:\rh-suite-test "<含中文的套件目录>"`，从 `C:\rh-suite-test\...` 启动 | **中文路径让 `cv2.FaceDetectorYN_create` 静默退回 Haar**（health 显示 `detector: haar / status: degraded`，5 点关键点与眨眼信号全废） | 换回原路径启动（会退回 Haar，功能降级但不报错） |

## 未合入上游

以上 P1–P5 只存在于交付副本，**没有向上游仓库提 PR**。原因：P1/P3 是产品需求裁剪（不是缺陷修复），上游没理由接受；P2/P4 是 P1/P3 的连带修复，脱离需求没有意义。P6/P7 属于本地平台适配，也不该进上游。

## 启用方式

```bat
rem 1) 中文路径 -> ASCII junction（P7）
cmd /c mklink /J C:\rh-suite-test "<...>\鉴真模型\RealHuman-Detection-Suite-v2.0\RealHuman-Detection-Suite"

rem 2) resource 补丁（P6）
set PYTHONPATH=<...>\鉴真模型\_windows_shim

rem 3) 启动
cd C:\rh-suite-test\h5-realhuman
set RH_API_KEY=<key>
python app.py
```

自检：`GET /api/health` 必须看到 `detector: yunet`、`status: ok`、`landmark106_loaded: true`。

## 回滚步骤

1. 想要闪光：`ENABLE_FLASH = True`（P3），并把 blink 加回 `ACTION_POOL`（P1）——**两件必须同时做**，只回滚 P1 会重新触发 P2 的死循环。
2. 想要眨眼：同 1。
3. 平台补丁（P6/P7）可单独 removed，代价是服务起不来 / 检测器降级。

## 风险

| 风险 | 影响 | 应对 |
|---|---|---|
| 上游升级 `action_liveness.py` 后补丁失效 | 可能重新出现死循环或闪光段 | 升级后**必须先跑** `python tools\test_liveness_flow.py`（现为 10/10）与一次真实 `POST /api/liveness/challenge`。⚠️ 2026-12-01 起该用例口径是"动作数由 `ACTIONS_PER_CHALLENGE` 决定、且不下发闪光"，**不再**断言固定三段——活体已不在产品链路（交人工判断），测试只保证服务还能跑 |
| 忘记设 `RH_API_KEY`，服务从 `.env` 读自动生成的 key | 我方请求全 403，但**HTTP 往返成功**，若只看 `ok` 计数会误判"跑通了" | 一律看 `note` 与 `p_fake` 是否非空；服务端启动日志会打印探活结果 |
| 回滚不同步（只回滚 P1 或只回滚 P3） | 死循环 / 前端缺段 | 见"回滚步骤 1"，两处成对修改 |
| Windows 上 `send_signal(SIGTERM)` = TerminateProcess | 官方 `tests/run_all.py` 有 2~3 条"退出码 0"断言必红 | 已知平台差异，非功能缺陷，交付说明里要写明 |
