@echo off
setlocal
cd /d "%~dp0"
if not exist runtime mkdir runtime
echo stop>runtime\stop.signal
echo Requested local RentAgent shutdown.
