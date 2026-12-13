@echo off
chcp 936 >nul
for %%I in ("%~dp0") do set "ROOT=%%~fI"
title 声影鉴真 - 状态
cd /d "%ROOT%程序"
call "%ROOT%程序\start_all.bat" status
pause
exit /b 0
