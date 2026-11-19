@echo off
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0run-local.ps1"
if errorlevel 1 (
    echo Yai startup failed. See the message above and README.md.
    pause
    exit /b 1
)
