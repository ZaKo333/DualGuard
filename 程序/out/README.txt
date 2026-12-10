这个目录只放两类东西，别当仓库用：

1. **测试夹具**（要进版本控制的就这几个）
   - `face_ref.png` —— 人脸素材，`test_degradation` / `test_roi_pick` / `probe_*` 都靠它造样本
   - `cap_01.png` —— 会议截图素材，`test_baseline` / ROI 用例用
   - `speech_real_16k.wav` / `speech_fake_16k.wav` —— 音频探针素材
   - `roi_case_left.png` / `roi_case_right.png` —— ROI 择优用例的合成块（跑测试时生成）

   2026-12-01 清理时把这些一起归档掉了，结果 `test_baseline` / `test_degradation` /
   `test_roi_pick` 三条立刻变红（`RuntimeError: 素材里没有脸，无法造样本`）。
   夹具不是残留，删之前先跑 `python tools/run_tests.py`。

2. **运行时产物**（可随时删，不进版本控制）
   - `svc_*.log` —— `tools/svc_host.py` 合并的日志
   - `ui_*.png` / `roi_*.png` / `snapshot.png` —— 抓窗口和诊断图
   - `.svc_host.pid` —— 服务台单实例锁，**删之前先 `停止服务.bat`**，否则会留一个死锁

历史截图已归档到 `_对话与产物/out-20261201/`，文档里引用的图改放 `设计与开发文档/截图/`。
