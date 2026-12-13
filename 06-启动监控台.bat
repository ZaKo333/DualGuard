@echo off
chcp 936 >nul
for %%I in ("%~dp0") do set "ROOT=%%~fI"
title DualGuard - console
rem  2026-12-10: the PySide6 client (dist\ShenYingGuard) is retired and no longer
rem  shipped; the console is now the Electron shell under ui-shell, talking to :8000.
rem  ASCII only: cmd parses .bat bytes in the OEM codepage.
rem  三方机器上见过 PyInstaller onefile 报「Could not create temporary directory!」：
rem  它要先往 %TEMP% 解开自己，系统 TEMP 不可写/被策略清空时就起不来。
rem  包里有可写目录就先把 TEMP 指到包内（建不出来就回落到系统默认，不影响旧机器）。
if not exist "%ROOT%临时" mkdir "%ROOT%临时" >nul 2>&1
if exist "%ROOT%临时" set "TEMP=%ROOT%临时"
if exist "%ROOT%临时" set "TMP=%ROOT%临时"
if not exist "%ROOT%DualGuard.exe" (
  echo [FAIL] DualGuard.exe not found next to this file.
  pause
  exit /b 1
)
"%ROOT%DualGuard.exe" --only shell
if errorlevel 1 (
  echo [FAIL] console did not start; run 03 to start the stack, then 05 to see ports.
  pause
  exit /b 1
)
exit /b 0
