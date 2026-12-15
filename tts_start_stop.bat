@echo off
rem Atomic TTS Reader - toggle start/stop. PID file lives in
rem %LOCALAPPDATA%\AtomicTTS unless ATOMIC_TTS_DATA overrides it
rem (outside OneDrive sync; migrated on first run).
cd /d "%~dp0"
set "PIDFILE=%LOCALAPPDATA%\AtomicTTS\atomic_tts.pid"
if defined ATOMIC_TTS_DATA set "PIDFILE=%ATOMIC_TTS_DATA%\atomic_tts.pid"

if not exist "%PIDFILE%" goto :start

set "TTS_PID="
set /p TTS_PID=<"%PIDFILE%"
if not defined TTS_PID goto :empty_pid

echo Stopping reader (PID %TTS_PID%)...
taskkill /f /pid %TTS_PID% >nul 2>&1
if not errorlevel 1 goto :cleaned
echo PID %TTS_PID% is stale; stopping any pythonw.exe...
taskkill /f /im pythonw.exe >nul 2>&1
goto :cleaned

:empty_pid
echo PID file is empty; stopping any pythonw.exe...
taskkill /f /im pythonw.exe >nul 2>&1

:cleaned
del "%PIDFILE%" >nul 2>&1
echo Stopped. Run this file again to start.
goto :eof

:start
start "Atomic TTS" /min pythonw "%~dp0atomic_tts.py"
echo Started. Run this file again to stop it.
