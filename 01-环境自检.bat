@echo off
rem  DualGuard - environment self check (starts nothing).
rem  ASCII only: keep every byte under 0x7F. Non-ASCII bytes here (GBK comments,
rem  a Chinese temp-folder name) garble in cmd or in editors, so this file avoids
rem  them entirely: the temp folder is plain "tmp" and the bundled runtime is
rem  located by probing top-level dirs instead of spelling its Chinese name.
rem  2026-12-10: merged the old separate "env self check" launcher into this one.
rem    1) DualGuard.exe --check -> stack / models / devices / healthz
rem    2) check_env.py          -> python packages (numpy / cv2 / onnxruntime ...)
chcp 65001 >nul
title DualGuard - check
setlocal
cd /d "%~dp0"
rem  PyInstaller onefile unpacks itself into TEMP first. On locked-down machines
rem  that fails with "Could not create temporary directory!", so point TEMP at a
rem  writable folder inside the package when one can be created.
if not exist "%~dp0tmp" mkdir "%~dp0tmp" >nul 2>&1
if exist "%~dp0tmp" set "TEMP=%~dp0tmp"
if exist "%~dp0tmp" set "TMP=%~dp0tmp"
set "RC=0"

if exist "%~dp0DualGuard.exe" (
  "%~dp0DualGuard.exe" --check
  if errorlevel 1 set "RC=1"
) else (
  echo [WARN] DualGuard.exe not found next to this file.
)

set "PYEXE="
rem bundled runtime first: the pack ships <some-dir>\python311\python.exe
for /f "delims=" %%D in ('dir /b /ad "%~dp0" 2^>nul') do (
  if not defined PYEXE if exist "%~dp0%%D\python311\python.exe" set "PYEXE=%~dp0%%D\python311\python.exe"
)
if not defined PYEXE if defined PY_SY if exist "%PY_SY%" set "PYEXE=%PY_SY%"
if not defined PYEXE if defined PY if exist "%PY%" set "PYEXE=%PY%"
set "CAND=%USERPROFILE%\.conda\envs\shenying\python.exe"
if not defined PYEXE if exist "%CAND%" set "PYEXE=%CAND%"
if not defined PYEXE where python >nul 2>nul && set "PYEXE=python"

echo.
if defined PYEXE (
  echo --- python dependency check ---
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
