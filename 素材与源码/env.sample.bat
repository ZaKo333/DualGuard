@echo off
rem ============================================================
rem  本机专用配置示例：复制成 secrets.bat 再改（secrets.bat 不进版本库）
rem ============================================================

rem ---- Python 解释器（留空则用 PATH 里的 python）----
set "PY=python"

rem ---- 本项目服务端 ----
set "SHENYING_TOKEN=dev-token"

rem ---- 上游鉴真模型服务（不随仓库分发，见 README §五）----
rem 视频与音频最好拆成两个进程：一个进程同时加载两份 1.2GB 权重会互抢 CPU。
set "SHENYING_RECHECK_URL=http://127.0.0.1:10091"
set "SHENYING_AUDIO_RECHECK_URL=http://127.0.0.1:10092"
set "SHENYING_RECHECK_KEY=<填上游的 X-API-Key>"
set "SHENYING_AUDIO_RECHECK_KEY=%SHENYING_RECHECK_KEY%"

rem ---- 活体（当前已从产品链路移除，仅调试用）----
set "SHENYING_LIVENESS_URL=http://127.0.0.1:10090"
set "SHENYING_LIVENESS_KEY=<填上游的 X-API-Key>"
