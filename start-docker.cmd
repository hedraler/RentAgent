@echo off
setlocal
cd /d "%~dp0"
if exist "runtime\api-usage.STOP.json" (
  echo BUDGET_STOP. Execution is locked. Do not retry.
  exit /b 86
)
set "PYTHONUTF8=1"
call deploy\find-python.cmd
if errorlevel 1 exit /b 1
"%RENT_BOOT_PY%" %RENT_BOOT_VERSION% deploy\manage.py rebuild %*
if "%errorlevel%"=="86" exit /b 86
if errorlevel 1 (
  echo Start Docker Desktop with Linux containers and check README.md.
  pause
  exit /b 1
)
exit /b 0
