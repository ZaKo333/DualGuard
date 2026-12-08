# 52 · P3 后两层：语义层与 LLM 兜底

> 编号说明：原为 36，与既有文档撞号，2026-12-08 19:40 由 2号 改为 52。

> 一句话：规则层怕换词、怕长线铺垫；所以加一层**不认名词只认结构**的语义层，
> 再加一层**只在没定论时才问**的大模型。三层合成只有一个出口，合成规则只写一份。

## 一、为什么这么分层

| 层 | 认什么 | 代价 | 盲区 |
|---|---|---|---|
| 1 规则（`scam_rules.yaml`） | 关键词 + 高危组合 | 毫秒、可解释、可热改 | 换词就漏（"把资金转入监管账户"没有"安全账户"四个字） |
| 2 语义（`scam_semantic.yaml`） | 施压**结构**：时限/保密/冒充权威/指挥操作/后果恐吓/情绪勒索/收益承诺/资金索要 | 毫秒、本地 | 正常对话里也有单个特征（"我现在就要出门了"） |
| 3 LLM（`scam_llm.py`） | 整句语义，能读长线铺垫 | 1~3 秒、要 key、要联网 | 不可解释、会漂 |

关键的一条设计约束（我加的，理由在下一节）：

> **单一弱层不定罪。** 语义层或 LLM 单独说 danger，对外最多只到 warn；
> 要升到 danger，必须与另一层叠加（或命中语义层里的"结构性组合"）。

## 二、语义层

`configs/scam_semantic.yaml` 八组特征：

| 组 | 名称 | 例子 |
|---|---|---|
| S1 | 时限压迫 | 现在就 / 马上 / 半小时内 / 别挂电话 |
| S2 | 要求保密 | 不要告诉 / 别跟家里说 / 只有你知道 |
| S3 | 冒充权威 | 我是公安 / 工号 / 立案 / 涉嫌 / 配合调查 |
| S4 | 指挥操作 | 转到 / 下载 / 共享屏幕 / 报给我 / 验证码 |
| S5 | 后果恐吓 | 冻结 / 坐牢 / 抓你 / 影响征信 |
| S6 | 情绪勒索 | 求你了 / 只有你能帮我 / 最后一次 |
| S7 | 收益承诺 | 返利 / 佣金 / 稳赚 / 日结 |
| S8 | 资金索要 | 垫付 / 本金 / 充值 / 转一笔 / 打钱 |

判级：命中 ≥3 组 → danger；==2 组 → warn；≤1 组 → none。
另有五个"结构性组合"直接判 danger：`S1+S5`（限时+后果）、`S2+S4`（保密+指挥）、
`S3+S4`（权威+指挥）、`S7+S8`（收益+垫付）、`S2+S8`（保密+要钱，冒充老板的签名）。

**S7/S8 是测试逼出来的。** 第一版只有 S1–S6，四段真实话术里"刷单返利"只命中 1 组、
"冒充老板"只命中 2 组——都判不到 danger。加了两组之后：

```
刷单返利 → S1 时限 + S7 收益 + S8 资金 = 3 组 → danger
冒充老板 → S1 + S2 保密 + S8 资金     = 3 组 → danger（且命中 S2+S8 组合）
```

**S8 刻意不收泛泛的"转账"。** 收了会把"这个月房租我马上转给你"判成 warn；
只收"索要动作"（垫付/本金/充值/转一笔/打钱/转到我给）。

## 三、LLM 兜底

`server/core/scam_llm.py`，三条边界：

1. **没有 key 就是没有**：`available=False` 时 `judge()` 直接 `not_supported`，
   一次网络都不发。桌宠是常驻进程，不能因为没配 key 就每句超时 3 秒。
2. **不阻塞**：`ScamLlmAsync` 单槽（`threading.Condition` + 一个 daemon 线程），
   新句子直接顶掉旧的——桌宠关心"最近这句像不像"，不关心把每句都判完。
3. **只听不改**：结论要过 `combine()` 才能对外，单独 danger 只算 warn。

配置（环境变量优先，其次 `secrets.bat`）：

```bat
set "SHENYING_LLM_BASE_URL=https://api.deepseek.com/v1"
set "SHENYING_LLM_API_KEY=sk-..."
set "SHENYING_LLM_MODEL=deepseek-chat"      :: 可省，默认 deepseek-chat
set "SHENYING_LLM_TIMEOUT_S=3"
```

prompt 只要求输出一行 JSON `{"level":"none|warn|danger","reason":"…"}`；
解析失败按 `none` + `reason=parse_error`，**不猜**。markdown 包裹也能抠出 JSON。

## 四、合成规则（唯一出口）

`server/core/scam_semantic.py::combine(rule, semantic, llm) -> (level, 依据)`：

| 规则 | 语义 | LLM | 结论 |
|---|---|---|---|
| danger | 任意 | 任意 | **danger**（第一层本来就是强证据） |
| warn | warn/danger | 任意 | **danger**（两个独立信号叠加） |
| none | danger | 任意 | **warn**（语义单独不定罪） |
| none | none | danger | **warn**（LLM 单独不定罪） |
| warn | none | danger | **danger** |
| warn | none | none | warn |
| none | warn | none | warn |
| none | none | none | none |

LLM 的结论是**异步晚到**的：`poll()` 里拿到后才按 `_combine_cached(当前结论, llm)` 再叠一次，
只升不降。所以同一句话可能先出 `thinking`、几百毫秒后补一条 `alert`。

## 五、验证

| 用例 | 结果 |
|---|---|
| `tools/test_scam_rules.py` | **52/52**（规则层没被改坏） |
| `tools/test_scam_semantic.py` | **47/47**（四段真实话术全 danger；十条日常对话全 none；判级边界；`combine()` 12 种组合） |
| `tools/test_scam_llm.py` | **26/26**（没 key 不发请求、markdown 解析、垃圾/500/超时不抛、单槽只取最新） |
| `tools/test_pet_listener.py` | **61/61**（新增 12 条：语义合成、关掉语义退回 warn、LLM 单独只到 warn、LLM+规则→danger、LLM 不可用不问） |

真机侧：`tools/mic_cue.py --recheck --llm` 会在窗口里多显示一行"LLM 兜底：已接入/不可用（原因）"。

## 六、没做的（诚实清单）

1. **没有真实 key 的端到端**：本机没配 `SHENYING_LLM_*`，所以 LLM 层只验到"stub 服务器"这一步，
   真实模型判得准不准、3 秒够不够，都还没测。
2. **语义库没有用标注数据调过**：八组特征是照四段话术 + 常识写的，阈值（≥3 组 danger）是拍的。
   等有 50~100 条真人对话（正常 + 诈骗）再调，调之前只能当"提醒"用。
3. **LLM 的 prompt 没做对抗测试**：如果对方故意说得很慢、很客气（长线杀猪盘），
   LLM 会不会判 none，没验过。
4. **没有成本核算**：按每句一次、每次约 200 token 估，一小时连续说话约 900 句 ≈ 18 万 token。
   实际演示用不上这么多（只有前两层没定论时才问），但没实测。
