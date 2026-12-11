@echo off
chcp 936 >nul
title DualGuard - console
rem  2026-12-10: the PySide6 client (dist\ShenYingGuard) is retired and no longer
rem  shipped; the console is now the Electron shell under ui-shell, talking to :8000.
rem  ASCII only: cmd parses .bat bytes in the OEM codepage.
if not exist "%~dp0DualGuard.exe" (
  echo [FAIL] DualGuard.exe not found next to this file.
  pause
  exit /b 1
)
"%~dp0DualGuard.exe" --only shell
if errorlevel 1 (
  echo [FAIL] console did not start; run 03 to start the stack, then 05 to see ports.
  pause
  exit /b 1
)
exit /b 0
