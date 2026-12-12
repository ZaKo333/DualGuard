@echo off
rem  DualGuard - alias for DualGuard.exe (kept so old links still work).
rem  ASCII only: cmd parses .bat bytes in the OEM codepage.
chcp 936 >nul
title DualGuard
cd /d "%~dp0"
rem  三方机器上见过 PyInstaller onefile 报「Could not create temporary directory!」：
rem  它要先往 %TEMP% 解开自己，系统 TEMP 不可写/被策略清空时就起不来。
rem  包里有可写目录就先把 TEMP 指到包内（建不出来就回落到系统默认）。
if not exist "%~dp0临时" mkdir "%~dp0临时" >nul 2>&1
if exist "%~dp0临时" set "TEMP=%~dp0临时"
if exist "%~dp0临时" set "TMP=%~dp0临时"
if exist "%~dp0DualGuard.exe" (
  "%~dp0DualGuard.exe" %*
  exit /b %errorlevel%
)
rem  --- 开发树没有 DualGuard.exe（那是 PyInstaller 产物，不入 git）---
rem  回落到源码启动器：优先随包解释器，其次 conda shenying，最后 PATH 里的 python。
set "PY_DEV="
if exist "%~dp0运行环境\python311\python.exe" set "PY_DEV=%~dp0运行环境\python311\python.exe"
if not defined PY_DEV if exist "%USERPROFILE%\.conda\envs\shenying\python.exe" set "PY_DEV=%USERPROFILE%\.conda\envs\shenying\python.exe"
if not defined PY_DEV where python >nul 2>&1 && set "PY_DEV=python"
if defined PY_DEV if exist "%~dp0程序\tools\launch_all.py" (
  echo [dev] 没有 DualGuard.exe，用源码启动器 %PY_DEV%
  "%PY_DEV%" "%~dp0程序\tools\launch_all.py" %*
  exit /b %errorlevel%
)
echo [FAIL] DualGuard.exe not found next to this file.
echo        Run ????.bat first, or start the stack manually:
echo        ?????\start_all.bat
pause
exit /b 1