# tools 索引

47 个脚本按用途分七类。**日常只需要第一类**，其余是排障与一次性验收工具。

跑任何脚本都先 `cd 素材与源码`，用对应环境的 Python：

```bat
set PY_SY=C:\Users\ZAKO3333\.conda\envs\shenying\python.exe      :: 我们自己的东西
set PY_RHAI=C:\Users\ZAKO3333\.conda\envs\rhai\python.exe        :: 对端 h5 套件
```

---

## 一、日常入口

| 脚本 | 干什么 |
|---|---|
| `backends.py` | 切换后端档案：`list` / `show` / `use v21`（v2.0 已删除），自动处理 junction 与 `configs/backend.bat` |
| `record_clip.py` | 录会议窗口 + 回环音频 → `.mp4`/`.wav`/`.json` 三件套 |
| `baseline_run.py` | 样本跑分：抽帧 → 判真假 → 两列对照 + `AUC / EER / BPCER@FPR=1%` → `out\baseline_metrics.csv` |
| `ab_live.py` | 两套模型 A/B：`capture` 抓生产口径人脸补丁，`score` 对同一批帧分别打分 |
| `play_tone.py` | 放测试音，验证音频回环是否通 |

## 二、诊断探针

| 脚本 | 查什么 |
|---|---|
| `probe_windows.py` | 枚举可抓窗口，确认会议窗口 hwnd |
| `probe_capture.py` | 抓单个窗口测帧率 / 帧间差异 / 单帧耗时 |
| `probe_roi_diag.py` | 打印 ROI 候选与各自分数（调试"框错人"） |
| `probe_roi_resize.py` | 窗口缩放时 ROI 是否跟得住 |
| `snap_window.py` | 抓一帧存图 + 报告画面是否在动 |
| `probe_audio.py` | 列音频设备 + 回环自测 |
| `probe_audio_level.py` | 不同电平下音频模型的分数（查"是不是电平导致的"） |
| `probe_audio_recheck.py` | 实时节奏发 PCM，验证音频复核全链路 |
| `probe_stream.py` | 端到端老客户端（**不传 face_px/face_box，用它验档位会误判**） |
| `probe_view.py` | 连 `/ws/view` 看镜像流 |

## 三、样本与靶子（没有真人时用）

| 脚本 | 干什么 |
|---|---|
| `make_face_window.py` | 造"假会议窗口"靶子：人像 + 条纹噪声，可 `--beauty` 模拟磨皮、`--no-face` 造无脸场景 |
| `make_test_window.py` | 最简单的动画靶子（tkinter 圆点），验证 WGC 能抓 |
| `wait_meeting.py` | 轮询等腾讯会议窗口出现 |
| `grab_window.py` | 抓某个窗口自身画面（被遮挡也能抓），用于截图存证 |

## 四、回归测试（改完代码跑一遍）

| 脚本 | 覆盖 |
|---|---|
| `test_roi_pick.py` / `test_roi_min.py` / `test_roi_picker.py` | ROI 择优、最小尺寸与缩放跟随、人工框选交互 |
| `test_vote_gate.py` | 轮次去重、双路齐即投、票数与告警次数 |
| `test_static_verdict.py` | 画面静止 ≥3s 判"非实时" |
| `test_degradation.py` | 退化档位、降权、融合门限提高 |
| `test_vad_gate.py` | 音频静音门控 |
| `test_recheck.py` | 复核器窗口 / 单飞 / 超时 / 升级策略 |
| `test_stateful_session.py` | 有状态后端契约（frame_idx / seq_gap / reset） |
| `test_consent.py` | 隐私授权闸门 |
| `test_ui_logging.py` | 界面日志节流 |
| `test_liveness_dialog.py` / `test_liveness_flow.py` | 活体弹窗与挑战流程（已停用，留作回归） |
| `test_baseline.py` / `test_baseline_metrics.py` | 跑分脚本自身：口径、CSV 列、指标算法 |

## 五、验收与标定

| 脚本 | 用途 |
|---|---|
| `check_face_module.py` | 人脸模块验收（`--spec 模块:属性` / `--url` / `--stateful`），外部同学的第一道闸门 |
| `calibrate_degradation.py` | 实验室 PNG 上的退化标定（**只看趋势，阈值必须用真实帧重标**） |
| `calibrate_degradation_real.py` | 用真实会议帧重标退化阈值（现行阈值来自这里） |
| `calibrate_degradation_size.py` | 按人脸尺寸分档扫阈值 |
| `probe_degradation_e2e.py` | 真实 WebSocket 验退化档位与降权 |
| `probe_static_ws.py` | 真实 WebSocket 验静止判决 |
| `probe_stateful_wiring.py` | 有状态后端在真实会话里的接线 |
| `probe_rhai.py` | 上游 GenD / tropa 验收（图像 / 语音两套） |
| `probe_liveness.py` / `probe_liveness_ws.py` | 活体照片攻击验收（HTTP / WS 两条路） |

## 六、打包与维护

| 脚本 | 用途 |
|---|---|
| `export_session.py` | 导出本次对话记录（md + zip） |
| `_gen_start_all.py` | `start_all.bat` 生成器（GBK 落盘）。改启动脚本先改这里，再跑一次 |
| `_gen_launchers.py` | 根目录四个 .bat 启动器生成器 |
| `probe_no_face_throttle.py` | 无脸降帧实测 |

## 七、`_` 开头的文件

`_gen_*.py` 是生成器，不是日常脚本：改完跑一次，把产物（`.bat`）留下即可。运行方式 `python _gen_start_all.py`，会打印产物路径与字节数。
