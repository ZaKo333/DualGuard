@echo off
chcp 936 >nul
title 声影鉴真 - 停止服务
cd /d "%~dp0素材与源码"
call "%~dp0素材与源码\start_all.bat" stop
timeout /t 2 /nobreak >nul
exit /b 0
