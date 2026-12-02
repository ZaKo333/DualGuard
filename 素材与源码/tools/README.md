# tools 索引

**88 个脚本**，按用途分十一类。日常只碰第二类的前四支（`svc_host` / `smoke_local` / `run_tests` / `backends`），其余是排障、标定与一次性验收。

先看第一节那三个坑——它们不会报错，只会给你一份看起来正常的错数据。

跑任何脚本都先 `cd 素材与源码`，用对应环境的 Python：

```bat
set PY_SY=%USERPROFILE%\.conda\envs\shenying\python.exe      :: 我们自己的东西
set PY_RHAI=%USERPROFILE%\.conda\envs\rhai\python.exe        :: 对端 h5 套件
```

写 `%USERPROFILE%` 而不是本机用户名：别人 clone 下来双击也能跑。conda 装在非默认位置时，
在 `secrets.bat` 里覆盖 `PY_SY` / `PY_RHAI` 即可——启动脚本优先用你覆盖的那两个值。

---

## 一、三条必看（都是踩过的，全部"静默失败"）

**1. 中文路径**

| 现象 | 原因 | 正确写法 |
|---|---|---|
| `cv2.imwrite` 报成功但目录里没有文件 | OpenCV 对非 ASCII 路径静默失败 | `from shared.imgio import imwrite` |
| `cv2.VideoCapture` 打出 `fps=-1.0`、读 0 帧 | 相对路径 + `..` + 中文，OpenCV 打不开 | `p.resolve()` 转绝对路径再传 |
| `imread` 返回 None | 同上 | `from shared.imgio import imread` |

**2. 用 PowerShell 改中文文本**

- `Get-Content` + `Set-Content` 往返会把 UTF-8 中文按 GBK 重写 → YAML 里出现乱码、`interval_s` 变成汉字。**改配置文件用编辑器或 Python 显式 `encoding='utf-8'`。**
- `.ps1` 必须存成 **UTF-8 带 BOM**，否则 PowerShell 5.1 按 GBK 解析，中文字符串直接把语法搞崩（`Unexpected token`）。
- `powershell -File x.ps1` 传含中文的脚本会被 GBK 截断（报"请确保指定的位置存在声音文件"这种无关错误），改用 `pwsh -Command` 或写 `.py`。

**3. 配置与参数**

- YAML 里 `off` / `on` / `yes` / `no` 会被解析成**布尔值**，写 `"off"` 加引号。
- exe **只有 `--title`，没有 `--hwnd`**：按 hwnd 启动会 argparse 直接退出，白等 45 秒。
- `python -m uvicorn ... > out\x.log` 重定向**接不住**（文件 0 字节）；要日志就走 `tools\svc_host.py`（`out\svc_*.log`）。
- `svc_host.py` 的锁文件记录 `pid + 创建时间`：只看 pid 会在 pid 被系统复用时永远不放锁。

---

## 二、日常入口（★ = 每天会用的四支）

| 脚本 | 干什么 |
|---|---|
| ★ `svc_host.py` | **单窗口服务台**：起上游 + 我们服务端，日志前缀合并到同一终端并落 `out\svc_*.log`；Ctrl+C 全停 |
| ★ `smoke_local.py` | 一条命令验收本地全链路（不看准确率）：起服务 → 合成靶子 → 起客户端 → 查 `/api/sessions` 判 `runs/ok`、帧数、`contract_errors`；实测 14 项断言、26 秒 |
| ★ `run_tests.py` | 顺序跑全部 `test_*.py`，解析两种输出格式，`KNOWN_RED` 单列；退出码=有真红则 1。现网 **20/20 全绿** |
| ★ `backends.py` | 后端档案：`list` / `show` / `use v21`（v2.0 已于 2026-12-01 删除，`use v20` 会打印原因并退出 4） |
| `baseline_run.py` | 样本跑分：抽帧 → 判真假 → 两列对照 + `AUC / EER / BPCER@FPR=1%` → `out\baseline_metrics.csv` |
| `ab_live.py` | 两套上游 A/B：`capture` 抓生产口径人脸补丁，`score` 对同一批帧分别打分（留档用，v2.0 已删） |

## 三、录制与靶子

| 脚本 | 干什么 |
|---|---|
| `record_clip.py` | 录会议窗口 + 回环音频 → `.mp4`/`.wav`/`.json`；峰值 < -50 dBFS 会提示重录 |
| `record_take.py` | **分段录制**：按"准备 → 说第 i/N 段 → 停"自动切分，json 写 `segments[]`；自检平均电平/削波/人脸像素，不合格打 `[需要重录]` |
| `cue_window.py` | 置顶大字提示窗（给被测人看稿），`record_take` 会自己拉起它 |
| `show_image.py` | 全屏显示一张图 N 秒（隐藏光标、Esc 退出），用来拍"真静止"屏幕样本 |
| `play_tone.py` | 放测试音，验证音频回环是否通 |
| `wait_meeting.py` | 轮询等腾讯会议窗口出现 |
| `make_face_window.py` | 造"假会议窗口"靶子：人像 + 条纹噪声，`--beauty` 模拟磨皮、`--no-face` 造无脸场景 |
| `make_test_window.py` | 最简单的动画靶子（tkinter 圆点），验证 WGC 能抓 |
| `grab_window.py` | 抓某窗口自身画面（被遮挡也能抓）；最小化窗口要先 `ShowWindow(hwnd, 9)` |
| `snap_window.py` | 抓一帧存图 + 报告画面是否在动 |

## 四、系统与采集探针

| 脚本 | 查什么 |
|---|---|
| `probe_windows.py` | 枚举可抓窗口，确认会议窗口 hwnd |
| `probe_capture.py` | 抓单窗口测帧率 / 帧间差异 / 单帧耗时 |
| `probe_roi.py` / `probe_roi_diag.py` | ROI 候选与各自分数（调试"框错人"） |
| `probe_roi_resize.py` | 窗口缩放时 ROI 是否跟得住 |
| `probe_no_face_throttle.py` | 无脸降帧实测 |
| `probe_stream.py` | 端到端老客户端（**不传 `face_px`/`face_box`，用它验档位会误判**） |
| `probe_view.py` | 连 `/ws/view` 看镜像流 |
| `probe_stateful_wiring.py` | 有状态后端在真实会话里的接线（`frame_idx` / `seq_gap` / `reset`） |
| `probe_audio.py` | 列音频设备 + 回环自测 |
| `probe_audio_level.py` | 不同电平下音频模型的分数（查"是不是电平导致的"） |
| `probe_audio_recheck.py` | 实时节奏发 PCM，验证音频复核全链路 |

## 五、上游与契约验收

| 脚本 | 用途 |
|---|---|
| `probe_rhai.py` | 上游 GenD / tropa 验收（图像 / 语音两套） |
| `check_face_module.py` | 人脸模块验收（`--spec 模块:属性` / `--url` / `--stateful`），外部同学的第一道闸门 |
| `probe_degradation_e2e.py` | 真实 WebSocket 验退化档位与降权 |
| `probe_degrade_live.py` | 真机逐帧看退化档位（换量尺时用它对齐刻度） |
| `probe_static_ws.py` | 真实 WebSocket 验静止判决 |
| `probe_liveness.py` / `probe_liveness_ws.py` | 活体照片攻击验收（HTTP / WS 两条路；活体已不在产品链路） |

## 六、L2 实时性核验（眨眼 / 屏摄）——判据与实测

| 脚本 | 干什么 |
|---|---|
| `probe_blink.py` | 眨眼能量序列与事件数（早期版，判据选型的原始证据） |
| `probe_static_cues.py` | 试"翻拍 = 画面不动"：帧差 / 框位移 / 配准残差 / FFT，**全部分不开** |
| `probe_flicker_vs_structure.py` | 配准后分"平坦区 vs 特征区"看残差——同样被编码噪声埋掉 |
| `probe_lattice.py` | 屏幕像素栅格间距判据（合成摩尔纹 vs 真人，方向相反） |
| `probe_screen_vs_digital.py` | 受控对照：同一张脸"手机拍屏经会议" vs "浏览器数字原图" |
| `probe_hfr_three_way.py` | 三类同表：真人直拍 / 拍屏 / 数字原图，看 `hfr` 能不能分开 |
| `probe_recapture.py` | 拍屏四特征（成对尖峰 / 色度高频 / Laplacian / 漂移）——**成对尖峰恒真，已弃用** |
| `probe_r1_inventory.py` | R1 拍屏样本逐条体检（分辨率 / fps / 时长 / 人脸px / hfr 区间） |
| `probe_l2_compare.py` | 对每条片子跑全套 L2（眨眼 / `z(P1)` / `hfr`），传 `R1` 或 `L0` 只跑一边 |
| `probe_spsl.py` | SPSL 四特征逐帧取值（P1 高频比 / P2 相位梯度 / P3 棋盘纹 / P4 块效应），看分布与 `z` 是否合理 |

## 七、假样本与阈值

| 脚本 | 干什么 |
|---|---|
| `probe_fake_dist.py` | 按工具分层算假样本 `p_fake_patch` 分布（`--per-tool` 抽样 / `--all` 全量 / `--out` 换输出） |
| `probe_gend_r1.py` | R1 拍屏样本的 GenD 分数（看"屏幕 → 手机 → 会议"三级衰减） |
| `probe_covariates.py` | 低分漏检样本的协变量：人脸px / yaw·pitch·roll / 运动能量 / 清晰度 / 码率，三组对照 |
| `analyze_fake_full.py` | 全量假样本汇总：sha256 去重 → 拆"换脸类 / 只换声" → AUC、FPR 1%/0.5%/0% 三个工作点 |
| `propose_thresholds.py` | 一维扫 `enter_p`：按线上 EMA + 连续 N 批规则回放真人误报与假样本检出 |
| `threshold_grid.py` | 二维扫 `(enter, exit)`：误报=0 前提下检出最多 / 余量最大 / 滞回带 ≥0.12 |
| `ab_heavy_threshold.py` | 上游 `RHAI_HEAVY_THRESHOLD` 对照（`--arm` 采数据 / `--compare` 逐条比 Δ 与耗时） |
| `calibrate_audio.py` | 音频在会议域的真/假分布（实测：会议域真人 32% 的窗 ≥0.9，单阈值分不开） |
| `calibrate_spsl.py` | SPSL 四特征的真人基线（`mean/std` 数组 + `features` 名单，写 `configs/spsl_baseline.json`） |
| `probe_audio_evidence.py` | 自建音频证据轴：TTS 与真人 L0 的 `flatness` / 相位一致性分布 |

## 八、退化标定

| 脚本 | 用途 |
|---|---|
| `calibrate_degradation.py` | 实验室 PNG 上的退化标定（**只看趋势，阈值必须用真实帧重标**） |
| `calibrate_degradation_real.py` | 用真实会议帧重标退化阈值（现行阈值来自这里） |
| `calibrate_degradation_size.py` | 按人脸尺寸分档扫阈值（96px 的 `edge_density` 反而高于 320px，一套阈值必误判） |

## 九、数据整理与统计

| 脚本 | 干什么 |
|---|---|
| `build_splits.py` | 扫样本 sidecar → `splits.json`（单元 / 折 / `aux_units`），`--check` 比对磁盘；批次口径优先用实测 `batches_measured` |
| `stats_l0_perframe.py` | 按"每次上游调用"分组算批统计（`n_sent` 可能 8、回 4 个分），落 `统计\L0-批次统计.csv` |
| `stats_variance.py` | 人内 / 人间方差（实测人间 IQR 是人内的 3 倍，单一全局阈值必然误报+漏报） |
| `export_lowscore_frames.py` | 导出低分样本的整帧（带人脸框 + p75 标注）与真实送模型的补丁，人工看图用 |
| `organize_r1.py` | R1 拍屏样本改名归档（`R1-recapture-phone-NN_screen.mp4`）+ 改名对照表 + 同步 manifest，`--apply` 才动 |

## 十、回归测试（改完代码跑 `run_tests.py`）

| 脚本 | 覆盖 |
|---|---|
| `test_roi_pick.py` / `test_roi_min.py` / `test_roi_picker.py` | ROI 择优、最小尺寸与缩放跟随、人工框选交互 |
| `test_vote_gate.py` | 轮次去重、双路齐即投、票数与告警次数 |
| `test_face_aggregation.py` | 批内 p75 + 跨批中位数（抗单帧尖峰、同轮不重复入队、窗口不立刻翻转） |
| `test_face_size_tiers.py` | 人脸尺寸两档门（90px 可判 / 80px 退整图 / `face_px` 语义不被补丁尺寸污染） |
| `test_static_verdict.py` | 画面静止 ≥3s 判"非实时"（压过分数） |
| `test_degradation.py` | 退化档位、降权、融合门限提高 |
| `test_blink.py` | 眨眼：平稳不误报 / 单次计 1 / 长低不算 / 位移不误判 / 缺关键点不崩（22 条） |
| `test_audio_evidence.py` | 音频证据轴：声码器 / 真声 / 边界（16 条） |
| `test_stale_input.py` | 音频断流作废 + `_face_region` 尺寸取 `face_px` |
| `test_vad_gate.py` | 音频静音门控 |
| `test_recheck.py` | 复核器窗口 / 单飞 / 超时 / 升级策略 |
| `test_stateful_session.py` | 有状态后端契约（`frame_idx` / `seq_gap` / `reset`） |
| `test_consent.py` | 隐私授权闸门（未勾选禁用同意、撤回、版本变更失效） |
| `test_ui_logging.py` | 界面日志节流与省略号 |
| `test_liveness_dialog.py` / `test_liveness_flow.py` | 活体弹窗与挑战流程（**已不在产品链路**；`flow` 在 v2.1 原版上会 SKIP，因为去闪光补丁随 v2.0 退场） |
| `test_baseline.py` / `test_baseline_metrics.py` | 跑分脚本自身：口径、CSV 列、指标算法 |

## 十一、维护与一次性

| 脚本 | 用途 |
|---|---|
| `export_session.py` | 导出本次对话记录（md + zip） |
| `diff_suites.py` | 逐文件比对两套上游（**关键结论：两个大权重逐字节相同，差异在代码与阈值**） |
| `_gen_launchers.py` | 根目录四个 `.bat` 启动器生成器 |
| `_gen_start_all.py` | `start_all.bat` 生成器（GBK 落盘）。改启动脚本先改这里，再跑一次 |
| `_run_l0_baseline.py` | 一次性：L0 批量跑分（已被 `baseline_run.py` + `probe_fake_dist.py` 取代） |

> 打包与安装脚本不在本目录，在**项目根目录的 `tools\`**：`make_release.ps1`（打发布包）、
> `install_from_release.ps1`（从包安装）、`du_report.ps1`（分档体积看板，只读）。
> 这三个都用 PowerShell，且**必须存成 UTF-8 带 BOM**（见第一节）。

---

## 十二、写新脚本时的约定

1. **先 `sys.path.insert(0, str(ROOT))`**：`python tools\x.py` 时 `sys.path[0]` 是 `tools\`，不插会 `ModuleNotFoundError: No module named 'client'`。
2. **中文路径一律走 `shared/imgio.py`**，读视频先 `.resolve()`。
3. **连续写表要每个单元 `flush()` 整表重写**：`csv.DictWriter` 的 `fieldnames` 漏一列会在最后一刻 `ValueError`，跑了一小时的算完才崩。
4. **看不清就问上游**：`/api/v1/detect/cascade` 的 `data.stages.{light,heavy,natural}` 结构决定"哪一层给的分"，别凭猜。
