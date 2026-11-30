@echo off
setlocal
cd /d "%~dp0"
echo ============================================================
echo  DualGuard - environment self check
echo ============================================================
set "PYEXE="
if defined PY_SY if exist "%PY_SY%" set "PYEXE=%PY_SY%"
if not defined PYEXE if defined PY if exist "%PY%" set "PYEXE=%PY%"
set "CAND=%USERPROFILE%\.conda\envs\shenying\python.exe"
if not defined PYEXE if exist "%CAND%" set "PYEXE=%CAND%"
if not defined PYEXE where python >nul 2>nul && set "PYEXE=python"
if not defined PYEXE (
  echo [FAIL] python not found. Install Python 3.10+ or set PY= in secrets.bat
  pause
  exit /b 1
)
echo  using: %PYEXE%
echo.
"%PYEXE%" "%~dp0check_env.py" %*
set "RC=%ERRORLEVEL%"
echo.
if "%RC%"=="0" (echo OK.) else (echo FAILED - see FAIL lines above.)
pause
exit /b %RC%