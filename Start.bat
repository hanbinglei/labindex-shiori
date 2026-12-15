@echo off
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
if not exist ".venv\Scripts\python.exe" (
    echo Create the virtual environment first. See README.md.
    pause
    exit /b 1
)
.venv\Scripts\python.exe -m src.launcher
if errorlevel 1 (
    pause
    exit /b 1
)
exit /b 0
