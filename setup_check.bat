@echo off
cd /d "%~dp0"
set "PY="
where py >nul 2>&1
if not errorlevel 1 set "PY=py -3"
if defined PY goto :run
where python >nul 2>&1
if not errorlevel 1 set "PY=python"
if defined PY goto :run
echo Python was not found on PATH. Install Python 3.8 or newer from python.org.
pause
exit /b 1
:run
%PY% setup_check.py %*
echo.
pause
