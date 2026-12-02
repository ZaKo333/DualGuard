@echo off
chcp 936 >nul
title 声影鉴真 - 安装环境
setlocal
cd /d "%~dp0"
echo ============================================================
echo   DualGuard 安装环境
echo   conda 环境 + Python 依赖 + 模型附件 + 后端档案 + 自检
echo ============================================================
echo.
echo 前提：已装 conda（Miniconda / Anaconda），磁盘至少 8GB 空余。
echo 说明：模型和客户端 exe 不在 git 里，本脚本会从 GitHub Release 自动下载。
echo.
set "PS=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
if not exist "%PS%" set "PS=powershell"
"%PS%" -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\setup.ps1" %*
set "RC=%ERRORLEVEL%"
echo.
if "%RC%"=="0" (
  echo [完成] 环境就绪。接着双击 一键启动.bat
) else (
  echo [未完成] 退出码 %RC% —— 看上面红字 [ERR] 行给出的补救办法
)
echo.
pause
exit /b %RC%
