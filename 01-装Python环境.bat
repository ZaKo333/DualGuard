@echo off
rem DUALGUARD-SETUP-PYTHON  (marker used by ????.bat to find this file)
rem ============================================================
rem  DualGuard - Python runtime setup
rem  This file is ASCII-only on purpose: cmd parses .bat bytes in
rem  the OEM codepage, so any non-ASCII literal breaks paths.
rem  All Chinese output is printed by install_env.py instead.
rem ============================================================
setlocal
if /i "%~1"=="/nopause" set "NOPAUSE=1"
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"

echo ============================================================
echo  DualGuard - Python runtime
echo ============================================================
echo.

rem ---------- 1) reuse a python already on this machine ----------
set "PY="
for %%C in (python.exe python3.exe) do (
  if not defined PY (
    for /f "delims=" %%P in ('where %%C 2^>nul') do (
      if not defined PY set "PY=%%P"
    )
  )
)
if defined PY (
  "%PY%" -c "import sys;raise SystemExit(0 if sys.version_info[:2]>=(3,10) else 1)" >nul 2>&1
  if errorlevel 1 (
    echo  [skip] found python too old: %PY%
    set "PY="
  )
)
if defined PY (
  for /f "delims=" %%V in ('"%PY%" -c "import sys;print(\"%%d.%%d\"%%sys.version_info[:2])" 2^>nul') do set "PYVER=%%V"
  echo  [ OK ] using local python !PYVER! : %PY%
  goto :bootstrap
)

rem ---------- 2) reuse conda base python ----------
set "CONDA="
for %%D in (
  "%USERPROFILE%\miniconda3"
  "%USERPROFILE%\anaconda3"
  "%USERPROFILE%\miniforge3"
  "%ProgramData%\miniconda3"
  "%ProgramData%\anaconda3"
) do (
  if not defined CONDA if exist "%%~D\Scripts\conda.exe" set "CONDA=%%~D"
)
if defined CONDA (
  if exist "%CONDA%\python.exe" (
    echo  [ OK ] found conda, reuse its base python : %CONDA%\python.exe
    set "PY=%CONDA%\python.exe"
    goto :bootstrap
  )
)

rem ---------- 3) nothing usable: install Miniconda silently ----------
echo  [ .. ] no python 3.10+ found, will install Miniconda3 to %USERPROFILE%\miniconda3
echo         about 100 MB download, 400 MB on disk, one time only.
set "MEXE=%TEMP%\DualGuard-Miniconda3.exe"
if exist "%MEXE%" del /q "%MEXE%" >nul 2>&1
echo  [ .. ] downloading ...
curl -L --fail --retry 2 -o "%MEXE%" "https://mirrors.tuna.tsinghua.edu.cn/anaconda/miniconda/Miniconda3-latest-Windows-x86_64.exe" 2>nul
if not exist "%MEXE%" (
  powershell -NoProfile -ExecutionPolicy Bypass -Command "try{Invoke-WebRequest -Uri 'https://repo.anaconda.com/miniconda/Miniconda3-latest-Windows-x86_64.exe' -OutFile '%MEXE%' -UseBasicParsing}catch{exit 1}"
)
if not exist "%MEXE%" (
  echo  [FAIL] download failed. Check network / proxy, then run this file again.
  goto :fail
)
echo  [ .. ] installing (silent, 1-2 minutes) ...
start /wait "" "%MEXE%" /InstallationType=JustMe /RegisterPython=0 /AddToPath=0 /S /D=%USERPROFILE%\miniconda3
del /q "%MEXE%" >nul 2>&1
if not exist "%USERPROFILE%\miniconda3\python.exe" (
  echo  [FAIL] Miniconda install failed. Try the graphical installer from
  echo         https://docs.conda.io/en/latest/miniconda.html and run again.
  goto :fail
)
set "PY=%USERPROFILE%\miniconda3\python.exe"
echo  [ OK ] Miniconda installed.

:bootstrap
echo.
echo  [ .. ] preparing envs shenying + rhai (reuse if they exist) ...
"%PY%" "%ROOT%\install_env.py" --bootstrap
if errorlevel 1 goto :fail

echo.
echo ============================================================
echo  Done. Next: double-click  DualGuard.exe
echo ============================================================
if not defined NOPAUSE pause
exit /b 0

:fail
echo.
echo  Setup did not finish. Read the messages above.
if not defined NOPAUSE pause
exit /b 1