@echo off
chcp 65001 >nul
setlocal

rem ---- 本机专用配置：python 解释器路径、上游服务密钥 ----
rem 这个文件不进版本库（.gitignore 里 secrets.* 已覆盖），仓库里只有 start_server.bat。
if exist "%~dp0secrets.bat" call "%~dp0secrets.bat"
if not defined PY set "PY=python"

cd /d "%~dp0"

echo [声影鉴真 v2] 启动服务端 http://127.0.0.1:8000
set PYTHONIOENCODING=utf-8

rem ---- 人脸/音频后端走复核器（GenD 与 tropa 跑在 10091/10092）----
rem 后端名在 configs\server.yaml 里已经是 recheck，这里只放密钥：
rem 密钥不进 yaml，是因为 yaml 会被打进客户端安装包和文档截图。
set SHENYING_FACE_BACKEND=recheck
if not defined SHENYING_RECHECK_KEY set "SHENYING_RECHECK_KEY=change-me"
if not defined SHENYING_AUDIO_RECHECK_KEY set "SHENYING_AUDIO_RECHECK_KEY=%SHENYING_RECHECK_KEY%"

echo   人脸复核 %SHENYING_RECHECK_URL%
echo   音频复核 %SHENYING_AUDIO_RECHECK_URL%
echo   令牌     %SHENYING_TOKEN%
if "%SHENYING_RECHECK_KEY%"=="change-me" echo   [!] 未设置密钥，复核器会报 403（见 secrets.bat 示例）
echo.

"%PY%" -m uvicorn server.api.main:app --host 127.0.0.1 --port 8000 --log-level info
pause
