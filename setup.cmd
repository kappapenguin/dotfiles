@echo off
setlocal
set "SETUP_PY=%~dp0setup.py"
set "PY_CHECK=import sys; sys.exit(0 if sys.platform == 'win32' and sys.version_info >= (3, 8) else 1)"
py -3 -c "%PY_CHECK%" >nul 2>nul
if not errorlevel 1 goto run_py
python -c "%PY_CHECK%" >nul 2>nul
if not errorlevel 1 goto run_python
python3 -c "%PY_CHECK%" >nul 2>nul
if not errorlevel 1 goto run_python3
echo Python 3.8+ not found. Install via: winget install -e --id Python.Python.3.13 1>&2
exit /b 1
:run_py
py -3 "%SETUP_PY%" %*
exit /b %ERRORLEVEL%
:run_python
python "%SETUP_PY%" %*
exit /b %ERRORLEVEL%
:run_python3
python3 "%SETUP_PY%" %*
exit /b %ERRORLEVEL%
