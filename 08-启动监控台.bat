@echo off
chcp 936 >nul
title DualGuard - console
rem  Open the monitoring console (Electron shell) that talks to :8000.
rem  ASCII only: cmd parses .bat bytes in the OEM codepage.
rem  2026-12-10: replaces the retired PySide6 client (dist\ShenYingGuard) which
rem  no longer ships; the console is the Electron shell under 界面\ui-shell.
cd /d "%~dp0"
if not exist "%~dp0DualGuard.exe" (
  echo [FAIL] DualGuard.exe not found next to this file.
  pause
  exit /b 1
)
"%~dp0DualGuard.exe" --only shell
if errorlevel 1 (
  echo.
  echo [FAIL] console did not start. Run 07 ??? first, then see 使用说明.txt
  pause
  exit /b 1
)
exit /b 0
