@echo off
chcp 936 >nul
title 声影鉴真 - 状态
cd /d "%~dp0素材与源码"
call "%~dp0素材与源码\start_all.bat" status
pause
exit /b 0
