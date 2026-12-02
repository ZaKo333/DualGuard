@echo off
chcp 936 >nul
title 声影鉴真 - 一键启动
setlocal EnableDelayedExpansion
cd /d "%~dp0"

if not exist "%~dp0素材与源码\configs\backend.bat" (
  echo [提示] 还没装环境（缺 configs\backend.bat），先跑 安装环境.bat
  echo        3 秒后自动打开它...
  ping -n 4 127.0.0.1 >nul
  call "%~dp0安装环境.bat"
  if errorlevel 1 (
    echo [停止] 环境没装好，启动取消
    exit /b 1
  )
)

echo == 启动服务（上游 GenD/tropa + 我们的服务端）==
call "%~dp0素材与源码\start_all.bat"
if errorlevel 1 (
  echo.
  echo [FAIL] 服务启动失败。看 素材与源码\out\svc_genD.log 与 svc_ours.log
  pause
  exit /b 1
)

rem  等 8000 就绪（最多 120 秒）。用 ping 而不是 timeout：
rem  timeout 在 stdin 被重定向时会报"该进程不支持上下文交互"并白等。
set "LEFT=120"
:wait8000
netstat -ano | findstr /c:":8000 " | findstr /c:"LISTENING" >nul 2>&1
if not errorlevel 1 goto :ready
if %LEFT% LEQ 0 goto :timeout
ping -n 4 127.0.0.1 >nul
set /a LEFT-=3
goto :wait8000

:timeout
echo [WARN] 120 秒内服务端还没就绪，仍尝试拉起客户端
echo        模型首次加载要 1-3 分钟；用 查看状态.bat 跟进
goto :client

:ready
echo [OK] 服务端就绪：http://127.0.0.1:8000

:client
if not exist "%~dp0素材与源码\dist\ShenYingGuard\ShenYingGuard.exe" (
  echo [FAIL] 找不到客户端 exe（它在 Release 的 client-exe.zip 里）
  echo        重跑 安装环境.bat 让它下载并解压
  pause
  exit /b 1
)
echo 启动客户端...
start "" "%~dp0素材与源码\dist\ShenYingGuard\ShenYingGuard.exe" --services --i-consent
echo.
echo 全部起来了。服务在后台最小化窗口里跑，日志在 素材与源码\out\。
echo 要全部停掉：双击 停止服务.bat
ping -n 4 127.0.0.1 >nul
exit /b 0
