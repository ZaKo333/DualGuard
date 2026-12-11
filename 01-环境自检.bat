@echo off
rem  DualGuard - environment self check (starts nothing). ASCII only.
rem  2026-12-10: merged the old separate "env self check" launcher into this one.
rem    1) DualGuard.exe --check -> stack / models / devices / healthz
rem    2) check_env.py          -> python packages (numpy / cv2 / onnxruntime ...)
chcp 936 >nul
title DualGuard - check
setlocal
cd /d "%~dp0"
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
