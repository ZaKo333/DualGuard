@echo off
rem  DualGuard - alias for DualGuard.exe (kept so old links still work).
rem  ASCII only: cmd parses .bat bytes in the OEM codepage.
chcp 936 >nul
title DualGuard
cd /d "%~dp0"
if exist "%~dp0DualGuard.exe" (
  "%~dp0DualGuard.exe" %*
  exit /b %errorlevel%
)
echo [FAIL] DualGuard.exe not found next to this file.
echo        Run ????.bat first, or start the stack manually:
echo        ?????\start_all.bat
pause
exit /b 1