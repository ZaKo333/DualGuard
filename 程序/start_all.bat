@echo off
chcp 936 >nul
setlocal EnableDelayedExpansion

rem ============================================================================
rem  声影鉴真 v2 —— 一键启动
rem
rem  后端档案由 configs\backend.bat 提供（2026-12-01 起只剩 v2.1 一套）：
rem      python tools\backends.py use v21    切到 v2.1
rem      python tools\backends.py list       看现有档案（v2.0 已删除）
rem
rem  进程数：
rem      SINGLE_UPSTREAM=1（默认）→ 上游只起 1 个进程，同时提供视觉与音频
rem      SINGLE_UPSTREAM=0        → 视觉、音频各起 1 个（老做法，CPU 更宽裕）
rem  加上我们自己的服务端，最少 2 个进程；活体服务默认也起（已停用，回归测试用）。
rem
rem  四个服务窗口都以**最小化**启动，输出写到 out\svc_*.log：
rem      type out\svc_genD.log        看人脸/音频上游
rem      type out\svc_ours.log        看我们服务端
rem
rem  用法：
rem      start_all.bat            启动并做健康检查
rem      start_all.bat stop       按端口关掉
rem      start_all.bat status     只看端口
rem
rem  注意：本文件必须存 GBK（chcp 936）。存 UTF-8 时 cmd 按字节解析，括号块里的
rem  中文会把命令行切断，报 '到上游套件：' 不是内部命令。
rem ============================================================================

rem  项目根 = 本目录(程序\)的上一级。%~dp0 自带尾反斜杠，%%~fI 负责规范化。
rem  这样 clone 到任意路径（中文、空格、U 盘）都能直接双击，不再写死本机路径。
for %%I in ("%~dp0..") do set "ROOT=%%~fI"
set "SRC=%~dp0"
if "%SRC:~-1%"=="\" set "SRC=%SRC:~0,-1%"
set "SHIM=%SRC%\_windows_shim"
set "LOGDIR=%SRC%\out"

rem  先读 secrets.bat：下面生成 backend.bat 时要用 PY_SY 选解释器
if exist "%~dp0secrets.bat" call "%~dp0secrets.bat"
rem  语序（2026-12-11 第四轮 P1-2）：先认随包 运行环境\python311，再用 conda 默认值。
rem  反过来写会把变量无条件设成 conda 路径，后面的 if not defined 兜底永远不成立，
rem  产品包上就是 [FAIL] 找不到 Python 环境。
if not defined PY_RHAI if exist "%~dp0..\运行环境\python311\python.exe" set "PY_RHAI=%~dp0..\运行环境\python311\python.exe"
if not defined PY_SY   if exist "%~dp0..\运行环境\python311\python.exe" set "PY_SY=%~dp0..\运行环境\python311\python.exe"
rem  没有随包环境（开发机）才退回 %USERPROFILE% 下的 conda 环境名
if not defined PY_RHAI set "PY_RHAI=%USERPROFILE%\.conda\envs\rhai\python.exe"
if not defined PY_SY   set "PY_SY=%USERPROFILE%\.conda\envs\shenying\python.exe"
if not defined SHENYING_TOKEN set "SHENYING_TOKEN=dev-token"
rem  SHENYING_RECHECK_KEY / SHENYING_AUDIO_RECHECK_KEY / SHENYING_LIVENESS_KEY 在 secrets.bat 里设置（见 secrets.sample.bat）
if not defined SHENYING_AUDIO_RECHECK_KEY set "SHENYING_AUDIO_RECHECK_KEY=%SHENYING_RECHECK_KEY%"
set "SY_TOKEN=%SHENYING_TOKEN%"
set "RHAI_KEY=%SHENYING_RECHECK_KEY%"
set "RH_KEY=%SHENYING_LIVENESS_KEY%"
set "PORT_OURS=8000"

rem  configs\backend.bat 与机器路径/端口相关，没进仓库：首次运行自动生成
if exist "%~dp0configs\backend.bat" goto :have_backend
echo [init] 首次运行：生成 configs\backend.bat（后端档案变量表）...
set "PYGEN="
if defined PY_SY if exist "%PY_SY%" set "PYGEN=%PY_SY%"
if not defined PYGEN if defined PY if exist "%PY%" set "PYGEN=%PY%"
if not defined PYGEN set "PYGEN=python"
"%PYGEN%" "%~dp0tools\backends.py" use v21
if not exist "%~dp0configs\backend.bat" (
  echo.
  echo [FAIL] 生成 configs\backend.bat 失败，最常见的原因是上游套件还没装。
  echo        双击项目根的 安装环境.bat（自动下模型 + 解压 + 建环境），再回来启动。
  exit /b 1
)
:have_backend

call "%~dp0configs\backend.bat"
if not defined SINGLE_UPSTREAM set "SINGLE_UPSTREAM=1"

rem  合并模式下音频复用视觉进程的端口
if "%SINGLE_UPSTREAM%"=="1" set "PORT_VOICE=%PORT_FACE%"

rem  等上游时要凑齐几个监听端口：单进程=上游1个+活体1个；双进程=再+音频1个
rem  活体默认不起，需要回归时 set WITH_LIVENESS=1 才多算 1 个端口
if "%SINGLE_UPSTREAM%"=="1" ( set "UPSTREAM_NEED=1" ) else ( set "UPSTREAM_NEED=2" )
if /i "%WITH_LIVENESS%"=="1" set /a UPSTREAM_NEED+=1

if /i "%~1"=="stop"   goto :stop
if /i "%~1"=="status" goto :status

rem  产品包没有 conda：PY_RHAI / PY_SY 都没定义时，用随包的 运行环境
if not defined PY_RHAI if exist "%~dp0..\运行环境\python311\python.exe" set "PY_RHAI=%~dp0..\运行环境\python311\python.exe"
if not defined PY_SY   if exist "%~dp0..\运行环境\python311\python.exe" set "PY_SY=%~dp0..\运行环境\python311\python.exe"
if not exist "%PY_RHAI%" goto :err_env
if not exist "%PY_SY%"   goto :err_env
if exist "%SUITE%\rh-ai-detector\app.py" goto :suite_ok
rem 产品包里没有 C:\rh-suite2：回落到随包的鉴真套件（第五轮 P1-2 / N8）
if exist "%~dp0..\鉴真模型\RealHuman-Detection-Suite-v2.1\RealHuman-Detection-Suite\rh-ai-detector\app.py" set "SUITE=%~dp0..\鉴真模型\RealHuman-Detection-Suite-v2.1\RealHuman-Detection-Suite"
:suite_ok
if not exist "%SUITE%\rh-ai-detector\app.py" goto :err_suite
if not exist "%LOGDIR%" mkdir "%LOGDIR%"

echo == 后端档案：%PROFILE_ID%  套件 %SUITE%
echo == 模式：%SINGLE_UPSTREAM% ^(1=上游单进程 / 0=视觉与音频分开^)
echo.

set "SVC=%SUITE%\rh-ai-detector"
set "ENV1=set PYTHONPATH=%SHIM%&& set RHAI_API_KEY=%RHAI_KEY%&& set RHAI_INTRA_THREADS=6&&"
if "%SINGLE_UPSTREAM%"=="1" (
  echo [1/3] 上游 视觉+音频 :%PORT_FACE%
  start "upstream-%PORT_FACE%" /MIN /D "%SVC%" cmd /c "%ENV1% set RHAI_PORT=%PORT_FACE%&& "%PY_RHAI%" app.py > "%LOGDIR%\svc_genD.log" 2>&1"
) else (
  echo [1/3] 人脸鉴伪 GenD  :%PORT_FACE%
  start "GenD-%PORT_FACE%" /MIN /D "%SVC%" cmd /c "%ENV1% set RHAI_PORT=%PORT_FACE%&& "%PY_RHAI%" app.py > "%LOGDIR%\svc_genD.log" 2>&1"
  echo [1/3] 音频鉴伪 tropa :%PORT_VOICE%
  start "tropa-%PORT_VOICE%" /MIN /D "%SVC%" cmd /c "%ENV1% set RHAI_PORT=%PORT_VOICE%&& "%PY_RHAI%" app.py > "%LOGDIR%\svc_tropa.log" 2>&1"
)

echo [2/3] 活体 h5-realhuman:%PORT_LIVE%  （默认不起；set WITH_LIVENESS=1 才启动）
if /i "%WITH_LIVENESS%"=="1" start "liveness-%PORT_LIVE%" /MIN /D "%SUITE%\h5-realhuman" cmd /c "set PYTHONPATH=%SHIM%&& set RH_API_KEY=%RH_KEY%&& set RH_PORT=%PORT_LIVE%&& "%PY_RHAI%" app.py > "%LOGDIR%\svc_live.log" 2>&1"

echo.
echo 等待上游加载完（GenD 1.2GB + tropa 1.2GB，冷启约 30~90 秒）...
rem  必须先等上游 LISTEN 再启动我们自己的服务端：服务端启动时会探 /api/health
rem  决定 recheck.available，探的时候上游没起就会缓存成 false。
call :wait_upstream 150

echo [3/3] 声影鉴真服务端 :%PORT_OURS%
start "shenying-%PORT_OURS%" /MIN /D "%SRC%" cmd /c "set SHENYING_TOKEN=%SY_TOKEN%&& set SHENYING_FACE_BACKEND=recheck&& set SHENYING_RECHECK_URL=http://127.0.0.1:%PORT_FACE%&& set SHENYING_RECHECK_KEY=%RHAI_KEY%&& set SHENYING_AUDIO_RECHECK_URL=http://127.0.0.1:%PORT_VOICE%&& set SHENYING_AUDIO_RECHECK_KEY=%RHAI_KEY%&& "%PY_SY%" -m uvicorn server.api.main:app --host 127.0.0.1 --port %PORT_OURS% --log-level warning > "%LOGDIR%\svc_ours.log" 2>&1"

echo.
echo 等待服务端就绪...
call :wait_ours 90
goto :status

:err_env
echo [FAIL] 找不到 Python 环境，检查 PY_RHAI / PY_SY
exit /b 1

:err_suite
echo [FAIL] 找不到上游套件 %SUITE%\rh-ai-detector\app.py
echo        检查档案：python tools\backends.py show
exit /b 1

:wait_ours
set "LEFT=%~1"
:wo_loop
netstat -ano | findstr /c:":%PORT_OURS% " | findstr /c:"LISTENING" >nul 2>&1
if not errorlevel 1 goto :wo_done
if %LEFT% LEQ 0 goto :wo_done
timeout /t 3 /nobreak >nul
set /a LEFT-=3
goto :wo_loop
:wo_done
exit /b 0

:wait_upstream
set "LEFT=%~1"
:up_loop
call :count_upstream
if !UP3! GEQ %UPSTREAM_NEED% goto :up_done
if %LEFT% LEQ 0 goto :up_done
timeout /t 3 /nobreak >nul
set /a LEFT-=3
goto :up_loop
:up_done
exit /b 0

:count_upstream
set /a UP3=0
for %%P in (%PORT_FACE% %PORT_LIVE%) do (
  netstat -ano | findstr /c:":%%P " | findstr /c:"LISTENING" >nul 2>&1
  if not errorlevel 1 set /a UP3+=1
)
if not "%SINGLE_UPSTREAM%"=="1" (
  netstat -ano | findstr /c:":%PORT_VOICE% " | findstr /c:"LISTENING" >nul 2>&1
  if not errorlevel 1 set /a UP3+=1
)
exit /b 0

:status
set "PORTS=%PORT_FACE% %PORT_LIVE% %PORT_OURS% 8770"
if not "%PORT_VOICE%"=="%PORT_FACE%" set "PORTS=%PORT_FACE% %PORT_VOICE% %PORT_LIVE% %PORT_OURS% 8770"
echo.
echo == 后端档案 %PROFILE_ID%  模式 %SINGLE_UPSTREAM% ==
for %%P in (%PORTS%) do (
  set "HIT="
  for /f "tokens=5" %%B in ('netstat -ano ^| findstr /c:":%%P " ^| findstr /c:"LISTENING"') do set "HIT=%%B"
  if defined HIT (echo    %%P  LISTEN  pid=!HIT!) else (echo    %%P  --      未启动)
)
echo.
echo 日志：%LOGDIR%\svc_genD.log  svc_tropa.log  svc_live.log  svc_ours.log
echo 自检：curl -H "Authorization: Bearer %SY_TOKEN%" http://127.0.0.1:%PORT_OURS%/api/model-info
echo.
exit /b 0

:stop
set "PORTS=%PORT_FACE% %PORT_LIVE% %PORT_OURS% 8770"
if not "%PORT_VOICE%"=="%PORT_FACE%" set "PORTS=%PORT_FACE% %PORT_VOICE% %PORT_LIVE% %PORT_OURS% 8770"
rem 2026-12-11（2号 报 P1-3）：原来只按端口关，漏了三样 —— 采集控制口 8770、
rem 桌宠 mic_cue.py、悬浮球 ball_state_host（后两个不占端口，靠 out\*.pid 找），
rem 而且 capture_host 拉起的子采集进程会变孤儿。完整停法在 tools\stop_all.py 里
rem （桌宠→球→采集口→服务端→上游，pid 文件 + 端口双保险），这里优先调它；
rem 只有 python 找不到时才退回按端口关。
set "PYSTOP="
if exist "%PY_SY%" set "PYSTOP=%PY_SY%"
if not defined PYSTOP if exist "%PY%" set "PYSTOP=%PY%"
if not defined PYSTOP set "PYSTOP=python"
if exist "%~dp0tools\stop_all.py" (
  "%PYSTOP%" "%~dp0tools\stop_all.py" %2 %3 %4 %5
  goto :stop_ports
)
echo == 按端口关停 ==
:stop_ports
rem --keep-upstream 时端口兜底只留「服务端 + 采集口」：上游 20091 要保留，
rem 其余（20090/20092）也不该被顺手杀掉。
if "%~2"=="--keep-upstream" (set "PORTS=%PORT_OURS% 8770") else (set "PORTS=%PORTS% 8770")
for %%P in (%PORTS%) do (
  for /f "tokens=5" %%B in ('netstat -ano ^| findstr /c:":%%P " ^| findstr /c:"LISTENING"') do (
    echo    kill port %%P pid=%%B
    taskkill /PID %%B /F >nul 2>&1
  )
)
echo 完成。
exit /b 0
