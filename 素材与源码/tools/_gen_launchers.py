from pathlib import Path

root = Path(__file__).resolve().parent.parent.parent  # 素材与源码 -> repo root

start = r"""@echo off
chcp 936 >nul
title 声影鉴真 - 服务（单窗口）
cd /d "%~dp0素材与源码"
rem  一个窗口跑全部服务：上游 / 活体 / 我们的服务端，日志带前缀合并在这里。
rem  Ctrl+C 或直接关窗口即可全部停止（svc_host 会 terminate 子进程）。
rem  secrets.bat 里可能只有 PY（shenying 环境），PY_SY 优先、其次 PY、最后 PATH。
rem  svc_host 只用标准库，任何 3.11 都能跑；但用固定解释器才不会随 PATH 变化。
if exist secrets.bat call secrets.bat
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
title 声影鉴真 - 停止服务
rem 本 bat 必须和 素材与源码\ 放同一层。%~dp0 是它自己的目录，拷到别处就找不到
rem start_all.bat——旧版会静默 exit 0，看着像"停了但其实没停"（2026-12-01 踩过）。
if not exist "%~dp0素材与源码\start_all.bat" (
  echo [错误] 找不到 "%~dp0素材与源码\start_all.bat"
  echo        请把 停止服务.bat 放在项目根目录（与 素材与源码 同级）再运行。
  pause
  exit /b 1
)
call "%~dp0素材与源码\start_all.bat" stop
rem 停完自己复核：端口还占着就明确说出来，别让人以为停了
ping -n 3 127.0.0.1 >nul
set "LEFT="
for %%P in (8000 20091 20092 20090) do (
  for /f "tokens=5" %%B in ('netstat -ano ^| findstr /c:":%%P " ^| findstr /c:"LISTENING"') do (
    echo [警告] 端口 %%P 仍被 pid=%%B 占用
    set "LEFT=1"
  )
)
if defined LEFT (
  echo [建议] 用 查看状态.bat 复查，或 taskkill /PID ^<pid^> /F 强制停止
) else (
  echo [完成] 8000 / 20091 / 20092 / 20090 均已释放
)
ping -n 3 127.0.0.1 >nul
exit /b 0
"""

status = r"""@echo off
chcp 936 >nul
title 声影鉴真 - 状态
cd /d "%~dp0素材与源码"
call "%~dp0素材与源码\start_all.bat" status
pause
exit /b 0
"""

client = r"""@echo off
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
"""

for name, text in (
    ("启动服务.bat", start),
    ("停止服务.bat", stop),
    ("查看状态.bat", status),
    ("启动客户端.bat", client),
):
    p = root / name
    p.write_text(text, encoding="gbk")
    print("written", p.name, p.stat().st_size, "bytes")
