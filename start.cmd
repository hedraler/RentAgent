@echo off
setlocal
cd /d "%~dp0"
if exist "runtime\api-usage.STOP.json" (
  echo BUDGET_STOP. Execution is locked. Do not retry.
  exit /b 86
)
chcp 65001 >nul
set "PYTHONUTF8=1"
if not exist ".venv\Scripts\python.exe" goto setup
".venv\Scripts\python.exe" -I -c "import sys; sys.exit(sys.version_info[:2] not in ((3,11),(3,12)))" >nul 2>&1
if errorlevel 1 goto setup
if exist "web\dist\index.html" goto launch
:setup
call setup.cmd
if errorlevel 1 goto fail
:launch
".venv\Scripts\python.exe" -X utf8 run_local.py --open %*
if "%errorlevel%"=="86" exit /b 86
if errorlevel 1 goto fail
exit /b 0
:fail
echo Startup failed. Check the instructions in README.md.
pause
exit /b 1
