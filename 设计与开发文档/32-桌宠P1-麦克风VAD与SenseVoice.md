# 32 · 桌宠 P1：麦克风常开 + VAD 切句 + SenseVoice 转写

> 一句话：**链路通了，而且没动一个新依赖** —— `shenying` 里早就有 `sherpa-onnx 2.0.3`，
> VAD 和 SenseVoice 都在里面，不碰 torch、不新建环境。

## 一、为什么不用新环境（2号 最担心的那点）

```
shenying 环境：
  sherpa-onnx 2.0.3        ← VAD + ASR 一体
    OfflineRecognizer.from_sense_voice   ✓
    VoiceActivityDetector + SileroVadModelConfig  ✓
  soundcard 0.4.6          ← 回环那套已经在用，顺手拿它录麦克风
  numpy 2.4.6 / onnxruntime 1.32.0
```

唯一新增的是两个**模型文件**（不进 git，放 `_对话与产物/模型/asr/`）：

| 文件 | 大小 | 来源 |
|---|---|---|
| `sensevoice/model.int8.onnx` | 228MB | `hf-mirror.com/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17` |
| `sensevoice/tokens.txt` | 308KB | 同上 |
| `vad/silero_vad.onnx` | 0.61MB | GitHub `k2-fsa/sherpa-onnx/releases/download/asr-models` |

下载坑：**GitHub 直连 HF 全部超时，`hf-mirror.com` 22 秒下完 228MB**；而 silero_vad 反过来只有
GitHub 那条通、hf-mirror 的三个路径都 404。所以两个文件走了两个源，不是笔误。

## 二、代码

| 文件 | 作用 |
|---|---|
| `server/core/mic_vad.py` | 麦克风采集 + Silero VAD 切句，产出 `Utterance(pcm, t_start, t_end, rms_dbfs, speech_s)` |
| `server/core/asr_sensevoice.py` | SenseVoice 封装，`transcribe(int16) -> (text, ms)`，懒加载、缺模型报明确错误 |
| `tools/probe_mic_asr.py` | 现场探针（详见第五节） |
| `tools/test_mic_vad.py` | 16 条确定性测试，不需要麦克风 |

## 三、三个关键决定

**1. 采集用 `soundcard` 而不是 `sounddevice`。** 环境里没装 sounddevice，而 soundcard 已经在用
（回环），少一个依赖少一个坑。已知冲突照旧避开：`comtypes` 不与 soundcard 同进程。

**2. 电平判据从"峰值"改成"RMS"。** 这条是被实测逼出来的：本机房环境噪声**峰值就有 -27dBFS**
（风扇、键盘、远处说话），按峰值判"有声"会 96% 的块都算有声，门等于没有。改 RMS 之后环境噪声
约 -55dBFS、正常说话 -30~-20dBFS，门设在 **-50dBFS** 才有区分度。

**3. 默认麦克风要跳过虚拟设备。** 本机 `sc.default_microphone()` 返回的是
`麦克风 (Steam Streaming Microphone)`，采出来是 **-180dBFS 的数字静音**——不排除的话桌宠"永远听不见"。
`_is_virtual()` 认 `steam streaming / virtual / vb-audio / voicemeeter / cable input`，
选设备时优先真实设备并打印用了哪个。

## 四、踩到的两个坑

**坑 1：`vad.pop()` 之后读 `seg.samples` 是空的。** 正确顺序是
`seg = vad.front → samples = np.asarray(seg.samples) → vad.pop()`。搞反了的表现极具迷惑性：
`voiced_blocks` 正常、`utterances` 恒 0，看起来像"VAD 没触发"，其实是数据被清了。

**坑 2：时间戳不能用墙钟。** 一开始 `t_start/t_end` 用 `time.monotonic()`，回放文件时全是 0.0~0.03s。
改成累计"已喂入样本数 / 采样率"之后，文件回放和实时监听都对得上，而且可测。

## 五、实测与验证

| 项 | 结果 |
|---|---|
| SenseVoice 加载 | **938ms**（含 warmup 1187ms） |
| 真人 5.12s 音频转写 | **187ms**，文本「来一首琵琶的歌。」（内容正确） |
| 短句（0.67s"嗯"） | **31ms** |
| `tools/test_mic_vad.py` | **16/16**：真人语音切 1 句（1.43s / -22.6dBFS）、纯静音 3s 切 0 句、纯正弦 1.2s 切 0 句（Silero 只认语音，不"见响就切"）、四个虚拟设备名判定、电平函数（静音 -120 / 满幅 0 / 半幅 -6） |
| 真机 10s（无人说话） | 采集 478 块、96% 有声块（环境噪声）、切 0 句 ✓ 符合预期 |

## 六、阈值实测：0.5 在本机麦克风上**完全测不到**

为了不依赖"等有人说话"，我用扬声器播放 `out/speech_real_16k.wav`（真人 5.12s），
让麦克风去听（笔记本扬声器 ↔ 麦克风阵列，弱耦合，比真人说话难）：

| Silero threshold | 检测到语音的块 | 切出句数 |
|---|---|---|
| **0.5（原默认）** | **0 / 452（0%）** | **0** |
| **0.3** | 56 / 451（12%） | 1（0.83s） |

同一段音频：收音期间麦克风最大 RMS **-33.2 dBFS**（说明确实听到了），但 Silero 的概率就是过不了 0.5。
麦克风峰值电平测量也印证了设备正常（-24.2 dBFS）。

**默认阈值因此改成 0.35**，并在探针里保留 `--threshold` 可调。改成 0.35 后的端到端结果：

```
[mic] 使用录音设备：麦克风阵列 (2- Realtek(R) Audio)
[  9.44s] 话 0.54s  -34.8dBFS ASR 31ms «嗯。»
切出 1 句 · 落盘 out/mic_takes/take001.wav
```

两点如实记：

1. **5.12s 的播放只切出 0.54s**——扬声器→麦克风的耦合太弱（声压衰减 + 房间混响），
   VAD 判到一小段就关句了。这不是切句逻辑的问题，文件回放（喂 PCM）能完整切出 1.43s。
2. **真人说话还没测**：需要有人对着麦克风说一句，用来定"0.35 是不是也偏低"。
   这是目前 P1 唯一的未验证项。

## 七、真人验证（0.35 通过）与可视化探针

为了让人知道"系统此刻确实在听"，加了一个置顶小窗 `素材与源码/tools/mic_cue.py`：
顶部状态点（绿=在听 / 橙=识别中 / 红=采集失败）、实时 RMS 电平条、最近一句文本与耗时。

真人对着麦克风实测（阈值 0.35、静音收句 0.8s）：

| 说的内容 | 句长 | 电平 | 识别耗时 | 文本 |
|---|---|---|---|---|
| 「牛逼」 | 0.92s | -30.0dBFS | **47ms** | «牛逼。» ✓ |
| 「你好」 | 0.76s | -31.0dBFS | **62ms** | «你好。» ✓ |

**结论：0.35 对真人正常音量是合适的**——两句都一次切出、一次识别正确，没有漏切也没有切碎。
（空闲时读数 -132dBFS 是 Realtek 驱动的噪声门把静音直接置零，不是采集故障；说话时能到 -30。）

顺带修了 `MicVad.stream()` 的回调签名：`on_block(序号, 已运行秒数, 本块 RMS dBFS)`。
原来只给前两个参数，可视化探针要画电平条却拿不到电平，只能在外面再读一次块（会破坏 VAD 状态机）。

## 八、P2：把"说完一句话"接进鉴真链路

新建 `素材与源码/server/core/pet_listener.py`，把三段接起来并产出 2号 形态契约里的那份 JSON：

```
MicVad 切句 → SenseVoice 转写 → AudioRechecker.feed(pcm) → poll() 取结论
            → PetEvent{status, message, message_level, evidence, ts}
```

三个关键约束（都写进了模块 docstring）：

1. **不自己造窗口逻辑**：tropa 是 4.04s 定长窗，`AudioRechecker` 已经在攒缓冲、不到 3.4s 不触发，
   `PetListener` 只负责喂，不重复实现。
2. **重复文本 3 秒内只产一次事件**（去标点后比对），但**音频照喂**——复核窗口靠声音不靠文本。
3. **回落时间由后端定**：`alert` 保持 6s 后回 `listening`；`thinking` 超 8s 没结论回 `listening` 并带
   `reason=timeout`。前端不自己数秒。

人话映射（≤24 字，超了截断加 …）：`thinking`→「听到了，正在判…」/ 真人→「这句是真人说的」/
AI→「这句话像是合成的」/ 空文本→「没听清，再说一次？」/ 超时→「这句没结论」。

验证：`tools/test_pet_listener.py` **31/31**（六态合法性、字段齐全、message 长度、去重窗口、
空文本、低分/高分判定、告警保持与回落、thinking 超时、无复核器不崩、NaN/字符串分数被忽略）。

两个探针都加了开关：`tools/probe_mic_asr.py --recheck`（控制台）与
`tools/mic_cue.py --recheck`（可视化窗多一行「语音鉴真：…」）。

**未完成的端到端**：用扬声器播语音触发 VAD 太弱（真人说话能过 0.35、喇叭回放过不了），
所以"真人说一句 → 拿到 voice_p → 出 alert/listening"这条还没在真机上跑通，等人说话。

### 八点一、联调时挖出来的三个真 bug（都不是"麦克风没声音"）

第一次把 `PetListener` 接到真麦克风上，现象是：切句正常、转写正常、`thinking` 正常，
然后**永远超时**成「这句没结论」，`audio_recheck.stats.runs` 是 0。查下来三层：

| # | 症状 | 真因 | 修法 |
|---|---|---|---|
| 1 | `runs` 恒 0 | `feed()` 只往环形缓冲塞样本，"要不要现在跑一批"由 `maybe_start()` 决定；服务端是每个音频包调一次，`PetListener.poll()` 里根本没调 | `poll()` 开头调 `rechecker.maybe_start()`（`getattr` 兜底，异常不炸） |
| 2 | `runs` 涨了但 `latest()` 永远是 None | `LatestOnlyWorker._deliver()` 在没有 asyncio 循环时直接 `return`——脚本/桌宠常驻线程没有 loop，结果被丢掉 | 无 loop 时改为在 worker 线程里直接 `_invoke()`；`call_soon_threadsafe` 抛 `RuntimeError` 也回落到直接调用 |
| 3 | `runs 1 / ok 0 / invalid 1`，note 写 `HTTP 403 缺少或错误的 X-API-Key` | 后端在 **import 期**就把 key 定死；`make_audio_rechecker()` 里再补环境已经晚了 | `server/api/main.py` 新增 `_ensure_upstream_keys()`（从 `secrets.bat` 读 `*_KEY` 塞进环境），并在 `CFG = load_cfg()` **之前**调用 |

修完实测（用 `out/speech_real_16k.wav` 5.12 秒真人语音喂进去）：

```
→ thinking  [info  ] 听到了，正在判…
[audio] 轮次 1 p=0.0092 flat=0.7446 phase=0.0993 hf=0.0149 → vocoder_like
→ listening [info  ] 这句是真人说的
2.2s 出结论   stats runs 1 ok 1 invalid 0 p50 2137.3
```

`tools/test_pet_listener.py` 补了一条回归（**poll 必须驱动复核器开轮**），现 **33/33**；
`run_tests` 绿 **30 / 跳过 1 / 共 31**。

三个 bug 的共同点：**它们都不报错**，只是"没结果"。所以联调时第一件事应该是看
`stats.runs / ok / invalid`，而不是怀疑麦克风。

## 九、下一步（P3 与桌面形态）

**tropa 要 4.04s（64600 样本）定长窗**，一句短话喂不满。所以 P2 的链路是：
`VAD 切句 → 攒够 4s 或句尾补静音 → 送 audio_recheck → 3 秒内重复文本丢弃`。
真正的复核频率约 **1 次/4s**，不是"每句一次"——这决定了 P2 的调用量估算。

## 七、还没做的

- 没有"边听边转"的流式输出（现在是句末一次性出文本）。SenseVoice 有流式版，但桌宠气泡只需要句末，先不引入。
- 没做降噪/回声消除（会议室里若开着外放会串音）。等 T7 彩排看是否必要。
- 模型文件不进 git：换机器要重新下（命令写在 `asr_sensevoice.py` 的报错里）。
