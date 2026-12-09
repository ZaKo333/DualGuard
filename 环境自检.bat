@echo off
rem  DualGuard - health check only, starts nothing. ASCII only.
chcp 936 >nul
title DualGuard - check
setlocal
cd /d "%~dp0"

if exist "%~dp0DualGuard.exe" (
  "%~dp0DualGuard.exe" --check
  echo.
  pause
  exit /b 0
)

set "ENVS=%USERPROFILE%\.conda\envs"
if not exist "%ENVS%" set "ENVS=%USERPROFILE%\miniconda3\envs"
if exist "%ENVS%\shenying\python.exe" (
  "%ENVS%\shenying\python.exe" "%~dp0install_env.py" --check
) else (
  echo [FAIL] no launcher exe and no conda env, run "install environment" first
)
echo.
pause