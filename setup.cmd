@echo off
setlocal
set "PS_BIN=powershell.exe"
where powershell.exe >nul 2>nul
if errorlevel 1 set "PS_BIN=pwsh.exe"
"%PS_BIN%" -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\setup.ps1" %*
exit /b %ERRORLEVEL%
