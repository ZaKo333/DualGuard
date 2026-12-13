# DualGuard · 声影鉴真

会议场景的实时音视频鉴真系统。抓取腾讯会议中对方的人脸与声音，本地调度上游模型分别判断「这段视频是否 AI 生成」「这段音频是否 AI 生成」，在桌面浮窗显示结论并告警。

视频与音频为两条独立判定通道，各自输出结论；判不了时输出「证据不足」，不给出「真人」结论。

---

## 架构

三个进程，全部在本机回环运行：

| 进程 | 端口 | Python 环境 | 职责 |
|---|---|---|---|
| 上游鉴真服务（rh-ai-detector） | 20091 | `rhai` | 模型推理：GenD 视觉 + tropa 音频 + YuNet 检脸 |
| 服务端适配层（uvicorn） | 8000 | `shenying` | 会话管理、双通道判定、复核调度、退化估计 |
| 采集（capture_host.py） | 8770 | Python 后台 | WGC 抓屏 + WASAPI 回环音频 + 检脸/ROI，界面在网页里 |
| 桌宠（mic_cue.py） | — | Python 后台 | 麦克风/回环 → VAD → 危险词前哨 → 音频单句直判 |
| 悬浮球（ball_state_host.py） | — | Python 后台 | 六态球 + 气泡 + 自动唤起监控台 |

数据流：

```
腾讯会议窗口 ──WGC──► 客户端 ──WS(二进制帧)──► 服务端 ──HTTP──► 上游模型
   声音 ──WASAPI──┘   (ROI 人脸 + PCM 音频)      (裁脸/切窗)        (GenD/tropa)
                                     ▲
                                     └── 结论回包（score JSON）──► 客户端浮窗
```

活体服务（20090）已从产品链路移除，不随主流程启动。

## 客户端—服务端通信

WebSocket 长连接：`ws://127.0.0.1:8000/ws/session?token=<token>`。

上行二进制帧 `SV02`，20 字节头 + JSON meta + payload：

| 字段 | 类型 | 说明 |
|---|---|---|
| magic | 4s | `b"SV02"` |
| mtype | B | 1 音频 / 2 人脸 JPEG / 3 心跳 / 4 配置 / 5 关闭 |
| flags | B | 标志位 |
| seq | uint32LE | 帧序号 |
| t_ms | uint64LE | 采集时间戳 |
| meta_len | uint16LE | meta 长度 |

- `mtype=1`：PCM16，16 kHz 单声道，250ms 一块（4000 样本）
- `mtype=2`：人脸 ROI 的 JPEG

下行同连接回 `score` JSON，含 `face` / `audio` / `fused` / `recheck` / `generated` 各轴。

REST 端点：`GET /healthz`（免鉴权）、`GET /api/sessions`、`GET /api/model-info`（Bearer token）。

## 仓库内容

仓库只含代码与配置。模型权重、密钥、样本不入库。

| 项 | 位置 | 说明 |
|---|---|---|
| 源码 | `程序/{client,server,shared,tools,configs}` | 全部 |
| YuNet 检脸模型 | `程序/models/yunet.onnx`（227KB） | 入库存，只框脸不判真假 |
| 上游套件 | `鉴真模型/`（约 2.3GB） | 不入库，从 Release 下载 |
| 客户端 exe | `程序/dist/` | 不入库，从 Release 下载 |
| 密钥 | `程序/secrets.bat` | 不入库，安装时从 sample 生成 |
| 基线样本 | `鉴真基线测试/视频/` | 不公开（真人生物特征） |

模型清单：

| 模型 | 文件 | 底座 | 许可 | 用途 |
|---|---|---|---|---|
| GenD | `models/vision/gend.onnx`（1.16GB） | CLIP ViT-L/14 | MIT（训练集 FF++ 为研究许可） | 视频换脸检测 |
| tropa | `voice/models/tropa/model.onnx`（1.2GB） | wav2vec2-xls-r-300m | Apache-2.0（训练数据未公开） | 音频合成检测 |
| YuNet | `models/front/face_detection_yunet_2023mar.onnx` | opencv_zoo | Apache-2.0 | 人脸检测 |

## 安装

前置：Windows 10/11，磁盘可用 ≥ 6GB，内存 ≥ 8GB，GPU 非必需。

**包里自带 Python 运行环境**（`运行环境\python311`，约 751MB / 1.1 万文件），不需要装 Python、conda 或任何依赖：

```
第 1 步  双击 02-一键启动.bat（等价于直接双击 DualGuard.exe）
第 2 步  （可选）双击 01-环境自检.bat 看模型、上游与端口是否齐
```

`DualGuard.exe` 就是启动器（PyInstaller 打包的 `程序\tools\launch_all.py`）：客户端窗口约 1.2 秒出现 → 上游鉴真引擎 :20091 冷启动加载 2.4GB 权重 → 服务端 :8000（约 8~10 秒）→ 采集口 :8770 → 桌宠 → 悬浮球。首屏会出现一条蓝色的「服务正在启动」，连上后自动消失。

手工分步：`01-环境自检.bat` / `03-启动服务.bat` / `05-查看状态.bat` / `04-停止服务.bat` / `06-启动监控台.bat`。

只有在 `运行环境\` 被误删时才需要兜底：`python 程序\tools\install_env.py --bootstrap`（本机需有 Python 3.10+，它会重建环境或退回 conda / venv）。缺 `鉴真模型\` 时用 `tools\setup.ps1 -SkipEnv` 下载套件；随包环境该装哪些包见 `程序\requirements-bundle.txt`。

演示模式（无上游套件时）：`set SHENYING_FACE_BACKEND=plugin` + `set SHENYING_FACE_PLUGIN=server.core.face.mock:analyze`，分数为哈希假值，界面标「演示数据」水印。

## 判定口径

| 项 | 值 |
|---|---|
| 融合权重 | 人脸 0.7 : 音频 0.3 |
| 告警门槛 | `enter_p` 0.65 / `exit_p` 0.50（服务端下发，界面不写死） |
| 音频轴 | `audio_ai_threshold` 1.01，等于关闭（tropa 会议域对真人给 0.90–0.99，不可用） |
| 人脸档位 | `<90px` 不判 / `90–129px` 参考（不参与告警）/ `130–159px` small / `≥160px` ok |
| 生成人脸轴 | 阈值 ≥ +4.30（200–300px）/ 0.0（≥300px），只加不删、不进融合 |
| 尖峰抑制 | `p≥0.75` 且 30 秒内有真人结论且涨幅 ≥0.25 时本轮不投票 |
| 静止判定 | 画面静止 ≥3 秒判「非实时」，压过分数 |
| 复核节奏 | 视觉 6.0s（window_frames=1）；音频周期 12.0s + 桌宠单句直判（说完即判，`--pet-no-gate` 自动开） |
| 首警延迟 | 幕4 换脸循环播 30~50s；幕5A 音频直判「说完 ≤6s / 起播 ≈ 素材时长+2.3s」（详见 `20-演示检查单.md` §3.2） |

生成人脸轴 `state` 三值：`suspected` / `clear` / `not_supported`。该轴独立于换脸检测，换脸片恒为 `clear`（换脸不改「生成」特征）。

## 评测与数据

样本命名：`L{档位}-{real|fake}-{工具}-{编号}_{场景}`。录制工具 `tools\record_clip.py`，产出 `.mp4` / `.wav` / `.json` 三件套。

跑分：`python tools\baseline_run.py --input <视频目录> --url http://127.0.0.1:20091`。输出三列分数（`p_fake_patch` 人脸裁剪原生 / `p_fake_raw` 整帧 / `p_fake_pipe` 管线口径）与 AUC / EER / BPCER。

采样与聚合口径见 `设计与开发文档\16`（Δ≤0.10 才 stable，才进 AUC 主表）。划分按身份 leave-one-person-out，同段不同档不跨集合。

## 性能

实测环境：i7-14650HX，24 逻辑核，纯 CPU 推理。

| 指标 | 值 |
|---|---|
| 客户端采集 | 12fps（`capture.fps`；实测换脸片 10–11fps） |
| 单帧编码 | ~14ms |
| 人脸检测 | YuNet 6–7ms/帧 |
| 视觉复核 | 1 帧/轮（`window_frames`），p50 ~1s，timeout 20s |
| 音频窗口 | 4.04s |

调节项：`UPSTREAM_THREADS`（上游推理线程，默认 4）、`recheck.interval_s`（视觉复核间隔，默认 6.0）、`audio_recheck.interval_s`（默认 12）、`capture.detect_every`（ROI 检测抽帧，默认 3）。

## 常见问题

**改了 `界面\web` 里的 css/js，壳里看不到变化。**
页面是 `loadFile()` 载入的，Electron 会把它们缓存在 userData 里。构建脚本 `_qa\build-monitor-live.mjs` 会给 `index.html` 里所有本地资源打同一个版本戳（`?v=YYYYMMDD-HHmm`），`route-settings.js` 动态注入 `monitor-live.js` 时读同一个值。**改完跑一次构建**，然后重启壳（Ctrl+R 不够，`clearCache()` 只在 `app.whenReady()` 时执行一次）。

**启动壳时报 `TypeError: Cannot read properties of undefined (reading 'commandLine')`。**
这台机器的环境变量里带着 `ELECTRON_RUN_AS_NODE=1`（很多 Node 工具链会设），Electron 会把自己当成 node 跑，`app.commandLine` 就不存在了。启动前清掉：

```powershell
Remove-Item Env:ELECTRON_RUN_AS_NODE
```

`06-启动监控台.bat` 与 `程序\tools\start_shell.ps1` 已经帮你清了，手敲 `electron.exe .` 才会踩到。

**页面显示「未接入 / Failed to fetch」，但服务端明明在跑。**
三种常见原因：①服务端 :8000 还没起（冷启动约 8–10 秒，首屏那一枪必然被拒，页面每 2 秒自动重试最多 30 次）；②「连接设置」里存着带 query 的旧地址（`http://127.0.0.1:8000/?bg=desktop` 这种），新版 `route-settings.js` 启动时会洗掉 `?`/`#` 并回写，仍然不对就点「重新连接」；③页面是 `file://` 打开的，跨域由壳的 `webSecurity:false` 放行，直接用浏览器打开 `index.html` 会被 CORS 拦住。
## 已知限制

- 阈值基于单人脸/单段音频的工程标定，未做跨数据集 EER 寻优。
- 会议视频人脸 90–155px，生成器指纹在该分辨率下大部分被压缩掉，是物理上限。
- 美颜/降噪/会议压缩削高频，与伪造伪影同形，可能双向误判。
- 只做帧级 + 有限时序，无完整口型-音频同步建模。
- 仅用于已取得对方知情同意的场景。

## 发版

Release 附件不随仓库分发。维护者执行：

```powershell
powershell -ExecutionPolicy Bypass -File tools\make_release.ps1
```

产出：

| 文件 | 内容 |
|---|---|
| `DualGuard-suite.7z.001`（多卷则 .002…） | 上游套件 `鉴真模型/`，1900MB 切卷 |
| `DualGuard-client-exe.zip` | `程序/dist/` |
| `install_from_release.ps1` | 安装脚本（校验 SHA256 → 拼卷 → 解压 → 生成 secrets.bat → check_env） |
| `SHA256SUMS.txt` / `MANIFEST.json` | 校验与清单 |
| `使用说明.md` | 随附件分发的说明书 |

安装方：`powershell -ExecutionPolicy Bypass -File install_from_release.ps1`，加 `-VerifyOnly` 只校验不落盘。

样本视频不发布。

## 许可

本项目代码 MIT（见 LICENSE）。上游模型许可见上表；GenD 训练集 FaceForensics++ 为研究许可，商用需自行评估；tropa 训练数据未公开，精度可能偏乐观。
