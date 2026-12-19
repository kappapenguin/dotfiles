@echo off
setlocal
set "REPO_ROOT=%~dp0"
if "%REPO_ROOT:~-1%"=="\" set "REPO_ROOT=%REPO_ROOT:~0,-1%"
set "SETUP_PY=%REPO_ROOT%\setup.py"
if not defined DOTFILES_PY_MODULE goto :detect
if defined PYTHONPATH set "PYTHONPATH=%REPO_ROOT%;%PYTHONPATH%"
if not defined PYTHONPATH set "PYTHONPATH=%REPO_ROOT%"
:detect
set "PY_CHECK=import sys; sys.exit(0 if sys.platform == 'win32' and sys.version_info >= (3, 12) else 1)"
for %%V in (-3 -3.15 -3.14 -3.13 -3.12) do (
  py %%V -c "%PY_CHECK%" >nul 2>nul
  if not errorlevel 1 (
    set "PY_VER=%%V"
    goto :run_py
  )
)
python -c "%PY_CHECK%" >nul 2>nul
if not errorlevel 1 goto :run_python
python3 -c "%PY_CHECK%" >nul 2>nul
if not errorlevel 1 goto :run_python3
echo Python 3.12+ not found. Install via: winget install -e --id Python.Python.3.15 1>&2
exit /b 1
:run_py
set "PY_CMD=py %PY_VER%"
goto :exec
:run_python
set "PY_CMD=python"
goto :exec
:run_python3
set "PY_CMD=python3"
:exec
if defined DOTFILES_PY_MODULE goto :exec_module
%PY_CMD% "%SETUP_PY%" %*
exit /b %ERRORLEVEL%
:exec_module
%PY_CMD% -m "%DOTFILES_PY_MODULE%" %*
exit /b %ERRORLEVEL%
