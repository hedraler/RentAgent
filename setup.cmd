@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
set "PYTHONUTF8=1"
call deploy\find-python.cmd
if errorlevel 1 exit /b 1
set "PY=.venv\Scripts\python.exe"
if /i "%RENT_BOOT_PY%"=="%PY%" goto install
if exist ".venv" (
  echo Incompatible or incomplete .venv. Keep a backup by renaming that folder, then retry.
  exit /b 1
)
"%RENT_BOOT_PY%" %RENT_BOOT_VERSION% -m venv .venv
if errorlevel 1 exit /b 1
:install
"%PY%" -m pip install --disable-pip-version-check -r requirements-dev.txt
if errorlevel 1 exit /b 1
if /i "%~1"=="--vectors" (
  "%PY%" -m pip install --disable-pip-version-check -r requirements-vectors.txt
  if errorlevel 1 exit /b 1
)
"%PY%" -m pip check
if errorlevel 1 exit /b 1
pushd web
call npm.cmd ci --no-audit --no-fund
if errorlevel 1 goto web_fail
call npm.cmd run build
if errorlevel 1 goto web_fail
popd
echo Ready. Double-click start.cmd to run without API charges.
exit /b 0
:web_fail
popd
exit /b 1
