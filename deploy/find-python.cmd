@echo off
rem Called from the project root. The caller owns SETLOCAL.
set "RENT_BOOT_PY="
set "RENT_BOOT_VERSION="
if exist ".venv\Scripts\python.exe" call :try ".venv\Scripts\python.exe"
if defined RENT_BOOT_PY exit /b 0
if defined RENT_PYTHON (
  call :try "%RENT_PYTHON%"
  goto checked
)
for %%V in (311 312) do (
  if not defined RENT_BOOT_PY if exist "%LOCALAPPDATA%\Programs\Python\Python%%V\python.exe" call :try "%LOCALAPPDATA%\Programs\Python\Python%%V\python.exe"
)
if not defined RENT_BOOT_PY call :try py.exe -3.11
if not defined RENT_BOOT_PY call :try py.exe -3.12
if not defined RENT_BOOT_PY call :try python.exe
:checked
if defined RENT_BOOT_PY exit /b 0
echo Python 3.11 or 3.12 required. Set RENT_PYTHON to the full python.exe path.
exit /b 1

:try
"%~1" %~2 -I -c "import sys; sys.exit(sys.version_info[:2] not in ((3,11),(3,12)))" >nul 2>&1
if errorlevel 1 exit /b 1
set "RENT_BOOT_PY=%~1"
set "RENT_BOOT_VERSION=%~2"
exit /b 0
