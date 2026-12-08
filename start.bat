@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

set "PY=python"
where py >nul 2>nul
if not errorlevel 1 set "PY=py -3"

if not exist ".venv\Scripts\python.exe" (
    echo [1/3] Creating virtual environment...
    %PY% -m venv .venv
    if errorlevel 1 goto :err
)

echo [2/3] Installing dependencies...
".venv\Scripts\python.exe" -m pip install -q --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto :err

echo [3/3] Starting watcher...
".venv\Scripts\python.exe" main.py %*
if errorlevel 1 goto :err
goto :eof

:err
echo.
echo Something went wrong. See the messages above.
pause
