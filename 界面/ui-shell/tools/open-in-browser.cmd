@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion
rem ============================================================
rem  兜底入口：Electron 壳起不来时，用默认浏览器打开同一个界面
rem  - 静态服务用 Windows 自带 PowerShell，不用 Python、不用 Node
rem  - 页面靠 ?api= 直连后端；后端已放行 http://127.0.0.1:<port> 的跨域
rem  - 关掉那个最小化的服务窗口 = 关掉服务
rem ============================================================

set "ROOT=%~dp0..\..\.."
for %%I in ("%ROOT%\界面\web") do set "WEB=%%~fI"
set "SRV=%~dp0serve-web.ps1"
set "API=http://127.0.0.1:8000"
set "PORT="

if not exist "%WEB%\index.html" (
  echo [FAIL] 找不到界面目录：%WEB%
  echo        这个脚本要放在 界面\ui-shell\tools\ 下运行。
  exit /b 1
)
if not exist "%SRV%" (
  echo [FAIL] 缺少 serve-web.ps1，和这个 cmd 放在同一目录。
  exit /b 1
)
where powershell >nul 2>&1
if errorlevel 1 (
  echo [FAIL] 找不到 powershell.exe —— 这不该发生，系统可能被裁过。
  exit /b 1
)

rem 找一个没被占的端口（8099 起，最多试到 8118）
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
start "DualGuard 静态服务" /min powershell -NoProfile -ExecutionPolicy Bypass -File "%SRV%" -Root "%WEB%" -Port %PORT%
ping -n 3 127.0.0.1 >nul

echo [2/3] 探一下服务在不在…
powershell -NoProfile -Command "try{$r=Invoke-WebRequest 'http://127.0.0.1:%PORT%/index.html' -UseBasicParsing -TimeoutSec 4; exit 0}catch{exit 1}" >nul 2>&1
if errorlevel 1 (
  echo [FAIL] 静态服务没起来。看那个「DualGuard 静态服务」窗口里的报错，常见是端口被占或权限问题。
  exit /b 1
)

echo [3/3] 用默认浏览器打开界面（后端 %API%）
start "" "http://127.0.0.1:%PORT%/index.html?bg=desktop&api=%API%"

echo.
echo 界面已在浏览器里。这个窗口留着别关，关了服务就停。
echo 提示：如果页面右上角显示「未接入」，说明后端 %API% 没起 —— 先跑 01-启动全部。
exit /b 0