@echo off
chcp 936 >nul
title 声影鉴真 - 停止服务
rem 本 bat 必须和 程序\ 放同一层。%~dp0 是它自己的目录，拷到别处就找不到
rem start_all.bat——旧版会静默 exit 0，看着像"停了但其实没停"（2026-12-01 踩过）。
if not exist "%~dp0程序\start_all.bat" (
  echo [错误] 找不到 "%~dp0程序\start_all.bat"
  echo        请把 04-停止服务.bat 放在项目根目录（与 程序 同级）再运行。
  pause
  exit /b 1
)
call "%~dp0程序\start_all.bat" stop
rem 停完自己复核：端口还占着就明确说出来，别让人以为停了
ping -n 3 127.0.0.1 >nul
set "LEFT="
rem 8770 是采集控制口（capture_host）：漏掉它 = 采集链还在往服务端送帧，
rem 桌宠却在关，下次启动会撞"端口已被占用"。2026-12-11 补（2号 报 P1-3）。
for %%P in (8000 20091 20092 20090 8770) do (
  for /f "tokens=5" %%B in ('netstat -ano ^| findstr /c:":%%P " ^| findstr /c:"LISTENING"') do (
    echo [警告] 端口 %%P 仍被 pid=%%B 占用
    set "LEFT=1"
  )
)
if defined LEFT (
  echo [建议] 用 05-查看状态.bat 复查，或 taskkill /PID ^<pid^> /F 强制停止
) else (
  echo [完成] 8000 / 20091 / 20092 / 20090 / 8770 均已释放
)
ping -n 3 127.0.0.1 >nul
exit /b 0
