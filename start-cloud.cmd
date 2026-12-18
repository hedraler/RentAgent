@echo off
setlocal
cd /d "%~dp0"
echo This profile enables metered Qwen, Embedding and Rerank calls.
call start.cmd --cloud %*
exit /b %errorlevel%
