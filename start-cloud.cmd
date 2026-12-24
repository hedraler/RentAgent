@echo off
setlocal
cd /d "%~dp0"
echo Starting demo cloud mode with the configured provider.
call start.cmd --cloud %*
exit /b %errorlevel%
