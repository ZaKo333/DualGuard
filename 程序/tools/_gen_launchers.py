from pathlib import Path

root = Path(__file__).resolve().parent.parent.parent  # 程序 -> repo root

start = r"""@echo off
chcp 936 >nul
for %%I in ("%~dp0") do set "ROOT=%%~fI"
title 声影鉴真 - 服务（单窗口）
cd /d "%ROOT%程序"
rem  三方机器上见过 PyInstaller onefile 报「Could not create temporary directory!」：
rem  它要先往 %TEMP% 解开自己，系统 TEMP 不可写/被策略清空时就起不来。
rem  包里有可写目录就先把 TEMP 指到包内（建不出来就回落到系统默认，不影响旧机器）。
if not exist "%ROOT%临时" mkdir "%ROOT%临时" >nul 2>&1
if exist "%ROOT%临时" set "TEMP=%ROOT%临时"
if exist "%ROOT%临时" set "TMP=%ROOT%临时"
rem  一个窗口跑全部服务：上游 / 活体 / 我们的服务端，日志带前缀合并在这里。
rem  Ctrl+C 或直接关窗口即可全部停止（svc_host 会 terminate 子进程）。
rem  secrets.bat 里可能只有 PY（shenying 环境），PY_SY 优先、其次 PY、最后 PATH。
rem  svc_host 只用标准库，任何 3.11 都能跑；但用固定解释器才不会随 PATH 变化。
if exist secrets.bat call secrets.bat
rem  产品包里有随包环境就优先它（secrets.bat 里的 PY 可能是别人机器的路径）
if exist "%ROOT%\运行环境\python311\python.exe" set "PY_SY=%ROOT%\运行环境\python311\python.exe"
set "PYBIN="
if defined PY_SY set "PYBIN=%PY_SY%"
if not defined PYBIN if defined PY set "PYBIN=%PY%"
if not defined PYBIN set "PYBIN=python"
"%PYBIN%" tools\svc_host.py
echo.
echo [服务已退出] 按任意键关闭窗口
pause >nul
exit /b 0
"""

stop = r"""@echo off
chcp 936 >nul
for %%I in ("%~dp0") do set "ROOT=%%~fI"
title 声影鉴真 - 停止服务
rem 本 bat 必须和 程序\ 放同一层。ROOT 是它自己的目录（见上 for 那行把它钉成绝对路径），拷到别处就找不到
rem start_all.bat——旧版会静默 exit 0，看着像"停了但其实没停"（2026-12-01 踩过）。
if not exist "%ROOT%程序\start_all.bat" (
  echo [错误] 找不到 "%ROOT%程序\start_all.bat"
  echo        请把 04-停止服务.bat 放在项目根目录（与 程序 同级）再运行。
  pause
  exit /b 1
)
call "%ROOT%程序\start_all.bat" stop
rem 停完自己复核：端口还占着就明确说出来，别让人以为停了
ping -n 3 127.0.0.1 >nul
set "LEFT="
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
"""

status = r"""@echo off
chcp 936 >nul
for %%I in ("%~dp0") do set "ROOT=%%~fI"
title 声影鉴真 - 状态
cd /d "%ROOT%程序"
call "%ROOT%程序\start_all.bat" status
pause
exit /b 0
"""

client = r"""@echo off
chcp 936 >nul
for %%I in ("%~dp0") do set "ROOT=%%~fI"
title DualGuard - console
rem  2026-12-10: the PySide6 client (dist\ShenYingGuard) is retired and no longer
rem  shipped; the console is now the Electron shell under ui-shell, talking to :8000.
rem  ASCII only: cmd parses .bat bytes in the OEM codepage.
rem  三方机器上见过 PyInstaller onefile 报「Could not create temporary directory!」：
rem  它要先往 %TEMP% 解开自己，系统 TEMP 不可写/被策略清空时就起不来。
rem  包里有可写目录就先把 TEMP 指到包内（建不出来就回落到系统默认，不影响旧机器）。
if not exist "%ROOT%临时" mkdir "%ROOT%临时" >nul 2>&1
if exist "%ROOT%临时" set "TEMP=%ROOT%临时"
if exist "%ROOT%临时" set "TMP=%ROOT%临时"
if not exist "%ROOT%DualGuard.exe" (
  echo [FAIL] DualGuard.exe not found next to this file.
  pause
  exit /b 1
)
"%ROOT%DualGuard.exe" --only shell
if errorlevel 1 (
  echo [FAIL] console did not start; run 03 to start the stack, then 05 to see ports.
  pause
  exit /b 1
)
exit /b 0
"""

for name, text in (
    ("03-启动服务.bat", start),
    ("04-停止服务.bat", stop),
    ("05-查看状态.bat", status),
    ("06-启动监控台.bat", client),
):
    p = root / name
    p.write_text(text, encoding="gbk")
    print("written", p.name, p.stat().st_size, "bytes")
