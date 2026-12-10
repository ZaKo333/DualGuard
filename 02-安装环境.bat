@echo off
rem ============================================================
rem  DualGuard - one click setup
rem  ASCII-only on purpose. The real work lives in the Chinese-named
rem  setup-python .bat next to this file; we locate it by "the .bat
rem  whose name is not ASCII-only", so no non-ASCII literal is needed.
rem ============================================================
setlocal enabledelayedexpansion
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"

echo ============================================================
echo  DualGuard - setup
echo ============================================================
echo.

rem locate the setup script by an ASCII marker inside it (its file name is Chinese,
rem which this ASCII-only file may not contain as a literal)
set "SETUP="
for %%F in ("%ROOT%\*.bat") do (
  if not defined SETUP (
    if /i not "%%~fF"=="%~f0" (
      findstr /m /c:"DUALGUARD-SETUP-PYTHON" "%%~fF" >nul 2>&1
      if not errorlevel 1 set "SETUP=%%~fF"
    )
  )
)
if not defined SETUP (
  echo  [FAIL] cannot locate the setup script in this folder.
  goto :fail
)
echo  Step 1/2  python + envs  ^(reuse if present^)
call "%SETUP%" /nopause
if errorlevel 1 goto :fail

echo.
echo  Step 2/2  verify
if exist "%ROOT%\DualGuard.exe" (
  "%ROOT%\DualGuard.exe" --check
) else (
  echo  [WARN] DualGuard.exe not found in package root.
)
echo.
echo ============================================================
echo  Done. Double-click DualGuard.exe to start everything.
echo ============================================================
pause
exit /b 0

:fail
echo.
echo  Setup failed. Read the messages above.
pause
exit /b 1