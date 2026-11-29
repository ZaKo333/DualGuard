@echo off
chcp 65001 >nul
setlocal

rem 本机专用配置（python 路径、密钥）放 secrets.bat，不进版本库
if exist "%~dp0secrets.bat" call "%~dp0secrets.bat"
if not defined PY set "PY=python"

cd /d "%~dp0"

echo [声影鉴真 v2] 启动客户端界面
set PYTHONIOENCODING=utf-8

"%PY%" -m client.ui %*
if errorlevel 1 pause
