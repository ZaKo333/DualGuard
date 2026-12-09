@echo off
rem ===========================================================
rem  DualGuard - install runtime environment, then self check
rem
rem  ASCII ONLY. cmd parses .bat bytes in the OEM codepage, so a
rem  UTF-8 Chinese string here breaks the line mid-byte and the
rem  tail runs as a command. All Chinese paths are handled by
rem  install_env.py instead.
rem ===========================================================
chcp 936 >nul
title DualGuard - setup
setlocal EnableDelayedExpansion
cd /d "%~dp0"

echo ===========================================================
echo  DualGuard - install environment
echo  Package root: %~dp0
echo ===========================================================
echo.

set "CONDA="
where conda >nul 2>nul
if not errorlevel 1 set "CONDA=conda"
if defined CONDA goto :have_conda

for %%R in ("%USERPROFILE%\miniconda3" "%USERPROFILE%\anaconda3" "%USERPROFILE%\miniforge3" "%ProgramData%\miniconda3" "%ProgramData%\anaconda3") do (
  if not defined CONDA if exist "%%~R\Scripts\conda.exe" set "CONDA=%%~R\Scripts\conda.exe"
)
if defined CONDA goto :have_conda

echo [FAIL] conda not found.
echo        Install Miniconda first, tick "Add to PATH", then run again.
goto :end_fail

:have_conda
echo [OK]   conda: %CONDA%
echo.

set "ENVS=%USERPROFILE%\.conda\envs"
if not exist "%ENVS%" set "ENVS=%USERPROFILE%\miniconda3\envs"

call :ensure_env shenying 3.11
if errorlevel 1 goto :end_fail
call :ensure_env rhai 3.11
if errorlevel 1 goto :end_fail

set "PY_SY=%ENVS%\shenying\python.exe"
set "PY_RH=%ENVS%\rhai\python.exe"
echo.

echo [3/4] Python packages
"%PY_SY%" -m pip install -q --disable-pip-version-check --upgrade pip
"%PY_RH%" -m pip install -q --disable-pip-version-check --upgrade pip
"%PY_SY%" "%~dp0install_env.py"
echo.
echo       upstream (rhai) packages
"%PY_RH%" -m pip install -q --disable-pip-version-check -r "%~dp0?????\requirements-rhai.txt"
if errorlevel 1 (
  echo [FAIL] upstream packages failed, see pip output above
  goto :end_fail
)
echo [OK]   upstream packages ready
echo.

echo ===========================================================
echo  Done.
echo.
echo  Next: double click DualGuard.exe in this folder.
echo  First start takes 30-90 s (models load into RAM, about 3 GB).
echo ===========================================================
pause
exit /b 0

:ensure_env
set "NAME=%~1"
set "PYVER=%~2"
set "TARGET=%ENVS%\%NAME%\python.exe"
if exist "%TARGET%" (
  echo [OK]   env %NAME% already exists
  exit /b 0
)
echo [..]   creating env %NAME% (python %PYVER%), can take a few minutes
call "%CONDA%" create -n %NAME% python=%PYVER% -y
if not exist "%TARGET%" (
  echo [FAIL] could not create env %NAME%
  exit /b 1
)
echo [OK]   env %NAME% created
exit /b 0

:end_fail
echo.
echo Setup did not finish. Fix the item above and run again.
pause
exit /b 1