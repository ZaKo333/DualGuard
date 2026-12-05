# 29 · T11 facecrop 全图兜底

> 一句话：`facecrop.crop()` 的 docstring 写着"检不出就自己找一张最大的脸"，这步**从来没实现**；补上之后，错位的 `face_box` 不再把整条复核链打成空转，首警从 27.6s 收到 **18.58s**。

## 一、问题（4号 定位，我复核）

```python
# server/core/facecrop.py（修前）
rect = self.detect(img, box)   # box 非 None → 只在框内找
if rect is None:
    return None                # ← 没有全图兜底
```

`session.py::_recheck_frame()` 拿到 `None` 就退回"整块 ROI 放大"送上游，ROI 里脸只占几十像素 → 上游 `code=2102 未检测到人脸`（0.02~0.09s 假快返回）。

现场三处矛盾同时出现才暴露它：

| 现象 | 值 |
|---|---|
| 主链路认为脸不小 | `faces_too_small = 0` |
| 复核却大面积空转 | `recheck ok=1 / invalid=28`，`faces_no_result` 94%~100% |
| 上游返回极快 | 0.02~0.09s（不是推理超时） |

根因是坐标空间：客户端给的 `face_box` 是**相对 ROI 的缩放后坐标**，和当时的 `max_width` 绑定（`facecrop.py:10` 注释自己写着"换个配置就对不上"）。

## 二、改法（`server/core/facecrop.py`）

```python
rect = self.detect(img, box)
if rect is None and box is not None and os.getenv("SHENYING_FACECROP_NO_FALLBACK") != "1":
    rect = self.detect(img, None)      # 框内检不出 → 全图找最大脸
if rect is None:
    return None
```

环境变量只用于复现"修复前"的统计做 A/B，生产不设。

## 三、验证

**1. 契约测试** `tools/test_facecrop.py`（新增）**10/10**：框给对、**框给错必须回退**、框越界不抛异常、纯噪声仍返回 `None`（兜底不能凭空造脸）、`box=None` 等价全图、两条路径定位到同一张脸（比 IoU 不比像素——检测器在 300×200 框里和 1400×900 整图上的内部缩放不同，框心会差几像素）。

**2. 行为对照**（`out/_demo_fallback.py`，故意给一个错位 box）：

```
画面 854x936，真实人脸框 (245, 383, 170, 239)
故意给错的 face_box = (517, 383, 93, 131)
修前（无兜底）：crop=None                      → 上游 2102
修后（有兜底）：crop=(224,224,3)，脸占比 0.59  → 正常出分
```

**3. 全量回归**：`run_tests` 绿 **25 / 跳过 1 / 共 26**（新增的就是 facecrop 这条）。

**4. 首警复测**（`tools/probe_alarm_latency.py`，素材 `A_p02_to_p01.mp4`，70 秒）：

| 时点 | 首警 | 说明 |
|---|---|---|
| 12-04 上午（interval 8） | 57.4s | 旧节奏 |
| 12-04 晚（interval 3） | 27.6s | T6 之后 |
| **12-05（本次）** | **18.58s** | `p_fake=0.812 ema=0.831 hits=3`，p50 0.885 |

**5. A/B 对照（重要且诚实）**：在"脸大又清楚"的靶子（b04 视频，脸 ~200px、854×936）上，开关切来切去统计**完全一样**——`ok 19/19` vs `18/18`、`invalid 0` vs `0`、`p50 6054ms` vs `5885ms`。也就是说这条 bug 在"box 本来就对"的输入上不会发作。它的价值是**兜住坐标错位/老客户端**那类输入，复现方式见上面第 2 条。

## 四、遗留

- 2号 要求的三样里，第 1 样（真推理耗时分布）在 A/B 里顺带量到：修后 `p50 5885ms`、`dropped 12`、`slow 0`、`face_fps 7.6`（修前 6054ms / 12 / 0 / 8.4）。因为 110 秒里真推理轮数没变（都 18~19 轮），`timeout_ms=8000` 仍然够用。
- 小脸场景（会议 117px）本机暂时复现不了——会议客户端没开、对方不在线；等下次开会补一组 `faces_no_result` 前后对比。
