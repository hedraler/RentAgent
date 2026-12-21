@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
call deploy\find-python.cmd
if errorlevel 1 exit /b 1
"%RENT_BOOT_PY%" %RENT_BOOT_VERSION% deploy\manage.py stop %*
exit /b %errorlevel%
