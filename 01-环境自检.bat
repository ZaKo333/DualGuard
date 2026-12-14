@echo off
rem  DualGuard - environment self check (starts nothing). ASCII only.
rem  2026-12-10: merged the old separate "env self check" launcher into this one.
rem    1) DualGuard.exe --check -> stack / models / devices / healthz
rem    2) check_env.py          -> python packages (numpy / cv2 / onnxruntime ...)
chcp 936 >nul
title DualGuard - check
setlocal
cd /d "%~dp0"
rem  三方机器上见过 PyInstaller onefile 报「Could not create temporary directory!」：
rem  它要先往 %TEMP% 解开自己，系统 TEMP 不可写/被策略清空时就起不来。
rem  包里有可写目录就先把 TEMP 指到包内（建不出来就回落到系统默认）。
if not exist "%~dp0临时" mkdir "%~dp0临时" >nul 2>&1
if exist "%~dp0临时" set "TEMP=%~dp0临时"
if exist "%~dp0临时" set "TMP=%~dp0临时"
set "RC=0"

if exist "%~dp0DualGuard.exe" (
  "%~dp0DualGuard.exe" --check
  if errorlevel 1 set "RC=1"
) else (
  echo [WARN] DualGuard.exe not found next to this file.
)

set "PYEXE="
rem bundled runtime first (file is saved as GBK: cmd decodes lines with chcp 936)
if exist "%~dp0运行环境\python311\python.exe" set "PYEXE=%~dp0运行环境\python311\python.exe"
if not defined PYEXE if defined PY_SY if exist "%PY_SY%" set "PYEXE=%PY_SY%"
if not defined PYEXE if defined PY if exist "%PY%" set "PYEXE=%PY%"
set "CAND=%USERPROFILE%\.conda\envs\shenying\python.exe"
if not defined PYEXE if exist "%CAND%" set "PYEXE=%CAND%"
if not defined PYEXE where python >nul 2>nul && set "PYEXE=python"

echo.
if defined PYEXE (
  echo --- python dependency check ---
  chcp 65001 >nul
  set "PYTHONIOENCODING=utf-8"
  "%PYEXE%" "%~dp0check_env.py"
  if errorlevel 1 set "RC=1"
) else (
  echo [WARN] python not found; skipped dependency check.
  echo        build the bundled runtime, or run this where Python 3.10+ exists.
)

echo.
if "%RC%"=="0" (echo ALL OK.) else (echo SOME CHECKS FAILED - see FAIL lines above.)
pause
exit /b %RC%
