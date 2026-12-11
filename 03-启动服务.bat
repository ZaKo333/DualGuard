@echo off
chcp 936 >nul
title 声影鉴真 - 服务（单窗口）
cd /d "%~dp0程序"
rem  一个窗口跑全部服务：上游 / 活体 / 我们的服务端，日志带前缀合并在这里。
rem  Ctrl+C 或直接关窗口即可全部停止（svc_host 会 terminate 子进程）。
rem  secrets.bat 里可能只有 PY（shenying 环境），PY_SY 优先、其次 PY、最后 PATH。
rem  svc_host 只用标准库，任何 3.11 都能跑；但用固定解释器才不会随 PATH 变化。
if exist secrets.bat call secrets.bat
rem  产品包里有随包环境就优先它（secrets.bat 里的 PY 可能是别人机器的路径）
if exist "%~dp0\运行环境\python311\python.exe" set "PY_SY=%~dp0\运行环境\python311\python.exe"
set "PYBIN="
if defined PY_SY set "PYBIN=%PY_SY%"
if not defined PYBIN if defined PY set "PYBIN=%PY%"
if not defined PYBIN set "PYBIN=python"
"%PYBIN%" tools\svc_host.py
echo.
echo [服务已退出] 按任意键关闭窗口
pause >nul
exit /b 0
