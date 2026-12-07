@echo off
rem ASCII only. Scanner for control chars / U+FFFD / eaten backslashes.
setlocal
set "HERE=%~dp0"
if not defined PY set "PY=python"
"%PY%" "%HERE%scan_encoding.py" %*
set "RC=%ERRORLEVEL%"
echo.
if "%RC%"=="0" (echo [OK] clean) else (echo [FAIL] see findings above)
echo.
pause
exit /b %RC%
