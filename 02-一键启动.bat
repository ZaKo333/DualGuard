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
echo [FAIL] DualGuard.exe not found next to this file.
echo        Run ????.bat first, or start the stack manually:
echo        ?????\start_all.bat
pause
exit /b 1