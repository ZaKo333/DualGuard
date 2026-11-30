@echo off
chcp 936 >nul
title 声影鉴真 - 客户端
set "EXE=%~dp0素材与源码\dist\ShenYingGuard\ShenYingGuard.exe"
if not exist "%EXE%" (
  echo [FAIL] 找不到客户端：%EXE%
  echo        先在 素材与源码 目录执行：
  echo        python -m PyInstaller packaging\client.spec --noconfirm
  pause
  exit /b 1
)
start "" "%EXE%" --services --i-consent
exit /b 0
