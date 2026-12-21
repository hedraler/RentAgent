@echo off
setlocal
cd /d "%~dp0"
if exist "runtime\api-usage.STOP.json" (
  echo BUDGET_STOP. Execution is locked. Do not retry.
  exit /b 86
)
echo Legacy demo profile. Metered requests require separate authorization and the shared budget.
call start.cmd --cloud %*
exit /b %errorlevel%
