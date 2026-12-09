"""生成 start_all.bat（GBK 落盘）。

⚠️ 2026-12-08 起 start_all.bat **是手工维护版**：`%~dp0..` 相对根、`configs\backend.bat`
自动生成、`secrets.bat` 加载、PY_RHAI/PY_SY/TOKEN 默认值等改动都只落在 .bat 里，
本模板没有同步。直接跑本脚本会把那些修复冲掉（实测 28 insertions / 35 deletions）。
因此默认**拒绝覆盖**，确需重生成请显式加 `--force`，之后必须人工补回上述四类改动。

改动点（相对上一版）：
1. 支持"单上游进程"：一个 rh-ai-detector 同时提供视觉与音频（SINGLE_UPSTREAM=1），
   少一个 1.2GB 模型进程、少一个窗口；实测 8 次人脸复核 + 3 次音频复核并发，
   无超时、无跳过（recheck p50 1395ms、audio p50 341ms）。
2. 四个服务窗口改为**最小化启动 + 输出落盘**（out\\svc_*.log），需要看日志时不用
   同时开着四个黑窗口。
3. 活体 h5-realhuman 默认不起（2026-12-08）：已判定停用，需要回归时设 WITH_LIVENESS=1。
"""

import sys
from pathlib import Path

BAT = Path(__file__).resolve().parent.parent / "start_all.bat"

if BAT.exists() and "--force" not in sys.argv:
    print(f"refused: {BAT} 是手工维护版，直接重生成会丢改动（见文件头注释）；确需覆盖请加 --force")
    raise SystemExit(2)

CONTENT = r"""@echo off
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

rem 2026-12-09: 用 bat 自身位置推根（本文件就在根目录），改名/挪盘都不用改
set "ROOT=%~dp0."
if "%ROOT:~-2%"=="\." set "ROOT=%ROOT:~0,-2%"
set "SRC=%ROOT%\素材与源码"
set "SHIM=%SRC%\_windows_shim"
set "LOGDIR=%SRC%\out"

if not exist "%~dp0configs\backend.bat" (
  echo [FAIL] 缺少 configs\backend.bat
  echo        先选一套后端：python tools\backends.py use v21
  exit /b 1
)
call "%~dp0configs\backend.bat"
if not defined SINGLE_UPSTREAM set "SINGLE_UPSTREAM=1"

rem  合并模式下音频复用视觉进程的端口
if "%SINGLE_UPSTREAM%"=="1" set "PORT_VOICE=%PORT_FACE%"

rem  等上游时要凑齐几个监听端口：单进程=上游1个；双进程=再+音频1个；
rem  活体服务默认不起（已判定停用），需要回归时 set WITH_LIVENESS=1 才多算 1 个
if "%SINGLE_UPSTREAM%"=="1" ( set "UPSTREAM_NEED=1" ) else ( set "UPSTREAM_NEED=2" )
if /i "%WITH_LIVENESS%"=="1" set /a UPSTREAM_NEED+=1

rem  默认值用 %USERPROFILE% 而不是写死本机用户名：别人 clone 下来也能双击起来，
rem  只有 conda 装在非默认位置的人才需要改（或直接在 secrets.bat 里覆盖 PY_RHAI/PY_SY）。
if not defined PY_RHAI set "PY_RHAI=%USERPROFILE%\.conda\envs\rhai\python.exe"
if not defined PY_SY   set "PY_SY=%USERPROFILE%\.conda\envs\shenying\python.exe"

if exist "%~dp0secrets.bat" call "%~dp0secrets.bat"
if not defined SHENYING_TOKEN set "SHENYING_TOKEN=dev-token"
rem  SHENYING_RECHECK_KEY / SHENYING_AUDIO_RECHECK_KEY / SHENYING_LIVENESS_KEY 在此文件同目录的 secrets.bat 里设置（见 secrets.sample.bat）
if not defined SHENYING_AUDIO_RECHECK_KEY set "SHENYING_AUDIO_RECHECK_KEY=%SHENYING_RECHECK_KEY%"
set "SY_TOKEN=%SHENYING_TOKEN%"
set "RHAI_KEY=%SHENYING_RECHECK_KEY%"
set "RH_KEY=%SHENYING_LIVENESS_KEY%"

set "PORT_OURS=8000"

if /i "%~1"=="stop"   goto :stop
if /i "%~1"=="status" goto :status

if not exist "%PY_RHAI%" goto :err_env
if not exist "%PY_SY%"   goto :err_env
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

rem  活体服务默认不起（2026-12-08 起）：它已判定停用，白占一个进程和 87MB；
rem  需要回归测试时在 secrets.bat 里 set "WITH_LIVENESS=1"，:wait_upstream 会自动多等 1 个端口。
if /i "%WITH_LIVENESS%"=="1" (
  echo [2/3] 活体 h5-realhuman:%PORT_LIVE%
  start "liveness-%PORT_LIVE%" /MIN /D "%SUITE%\h5-realhuman" cmd /c "set PYTHONPATH=%SHIM%&& set RH_API_KEY=%RH_KEY%&& set RH_PORT=%PORT_LIVE%&& "%PY_RHAI%" app.py > "%LOGDIR%\svc_live.log" 2>&1"
)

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
set "PORTS=%PORT_FACE% %PORT_LIVE% %PORT_OURS%"
if not "%PORT_VOICE%"=="%PORT_FACE%" set "PORTS=%PORT_FACE% %PORT_VOICE% %PORT_LIVE% %PORT_OURS%"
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
set "PORTS=%PORT_FACE% %PORT_LIVE% %PORT_OURS%"
if not "%PORT_VOICE%"=="%PORT_FACE%" set "PORTS=%PORT_FACE% %PORT_VOICE% %PORT_LIVE% %PORT_OURS%"
echo == 按端口关停 ==
for %%P in (%PORTS%) do (
  for /f "tokens=5" %%B in ('netstat -ano ^| findstr /c:":%%P " ^| findstr /c:"LISTENING"') do (
    echo    kill port %%P pid=%%B
    taskkill /PID %%B /F >nul 2>&1
  )
)
echo 完成。
exit /b 0
"""

BAT.write_text(CONTENT, encoding="gbk")
print(f"written {BAT} ({BAT.stat().st_size} bytes, gbk)")
