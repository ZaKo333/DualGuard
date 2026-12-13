@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion
rem ============================================================
rem  兜底入口：Electron 壳起不来时，用默认浏览器打开同一个界面
rem  - 只依赖 Python 标准库（包内 程序\runtime 里有）
rem  - 页面走 ?api= 直连后端；后端已放行 http://127.0.0.1:<port> 的跨域
rem  - 关掉这个窗口 = 关掉静态服务
rem ============================================================

set "ROOT=%~dp0..\.."
set "WEB=%ROOT%\界面\web"
set "PORT=8099"
set "API=http://127.0.0.1:8000"

if not exist "%WEB%\index.html" (
  echo [FAIL] 找不到界面目录：%WEB%
  echo        这个脚本要放在 界面\ui-shell\tools\ 下运行。
  exit /b 1
)

rem 找一个没被占的端口（8099 起，连试 20 个）
for /l %%P in (8099,1,8118) do (
  netstat -ano | findstr /r /c:":%%P .*LISTENING" >nul
  if errorlevel 1 (
    set "PORT=%%P"
    goto :found
  )
)
echo [FAIL] 8099-8118 都被占用了，先关掉占用端口的程序再试。
exit /b 1

:found
echo [1/3] 静态服务：http://127.0.0.1:%PORT%/  （根目录 %WEB%）
start "DualGuard 静态服务" /min /d "%WEB%" python -m http.server %PORT% --bind 127.0.0.1
timeout /t 2 >nul

echo [2/3] 探一下服务在不在…
powershell -NoProfile -Command "try{$r=Invoke-WebRequest 'http://127.0.0.1:%PORT%/index.html' -UseBasicParsing -TimeoutSec 4; exit 0}catch{exit 1}" >nul 2>&1
if errorlevel 1 (
  echo [FAIL] 静态服务没起来。装了 Python 吗？在命令行敲 python --version 看看。
  exit /b 1
)

echo [3/3] 用默认浏览器打开界面（后端 %API%）
start "" "http://127.0.0.1:%PORT%/index.html?bg=desktop&api=%API%"

echo.
echo 界面已在浏览器里。这个窗口留着别关，关了服务就停。
echo 提示：如果页面右上角显示「未接入」，说明后端 %API% 没起 —— 先跑 01-启动全部。
exit /b 0