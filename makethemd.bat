@echo off
setlocal
cd /d "%~dp0"

echo Starting MakeThemd...

set "VENV_PY=%~dp0.venv\Scripts\python.exe"
set "SETUP_PY="

rem The whole project runs on Python 3.12 (see makethemd\paths.py).
set "IS_312=import sys; sys.exit(sys.version_info[:2] != (3, 12))"

"%VENV_PY%" -c "%IS_312%" >nul 2>nul
if not errorlevel 1 (
    set SETUP_PY="%VENV_PY%"
    goto :setup
)

rem First start, or a .venv made with another Python: setup_env (re)creates it with 3.12.
py -3.12 -c "" >nul 2>nul
if not errorlevel 1 (
    set "SETUP_PY=py -3.12"
    goto :setup
)
python -c "%IS_312%" >nul 2>nul
if not errorlevel 1 (
    set "SETUP_PY=python"
    goto :setup
)

echo.
echo Python 3.12 was not found on this system.
echo Install Python 3.12 and enable the "Add to PATH" option.
echo See the README for the installation steps.
pause
exit /b 1

:setup
rem Creates .venv on the first start and picks the GPU or CPU engines for this machine.
%SETUP_PY% -m makethemd.setup_env
if errorlevel 1 goto :failed

rem weekly update of the downloader packages; the app starts even if it fails
"%VENV_PY%" -m makethemd.updater
"%VENV_PY%" -m makethemd
if not errorlevel 1 exit /b 0
echo.
echo The app stopped with an error.
pause
exit /b 1

:failed
echo.
echo The project environment could not be set up. See the message above.
pause
exit /b 1
