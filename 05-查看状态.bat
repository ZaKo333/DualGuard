@echo off
chcp 936 >nul
title 声影鉴真 - 状态
cd /d "%~dp0程序"
call "%~dp0程序\start_all.bat" status
pause
exit /b 0
