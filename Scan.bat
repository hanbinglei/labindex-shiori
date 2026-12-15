@echo off
setlocal
set PYTHONUTF8=1
set "PIPELINE_STATUS=0"
title LabIndex Shiori -- Scan Tool
cd /d "%~dp0"

echo =============================================
echo    LabIndex Shiori  -  Scan Tool
echo =============================================
echo(

set MEILI_PORT=7700

REM --- Check venv ---
if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] Virtual environment .venv not found.
    echo         Run: .venv\Scripts\pip install -r requirements.txt
    pause
    exit /b 1
)

REM --- Step 1: Folder selection ---
REM Uses standalone pick_folder.ps1 (no dynamic code generation).
REM InputBox for typing/pasting, or leave empty for graphical picker.
echo [1/3] Select a folder to scan...
echo(

if not exist "pick_folder.ps1" (
    echo [ERROR] pick_folder.ps1 not found next to this script.
    pause
    exit /b 1
)

set "SCAN_ROOT="
for /f "delims=" %%a in ('powershell -NoProfile -NoLogo -ExecutionPolicy Bypass -STA -File "%~dp0pick_folder.ps1"') do set "SCAN_ROOT=%%a"

if not defined SCAN_ROOT (
    echo(
    echo   Cancelled.
    pause
    exit /b 0
)

echo   [OK] Selected: "%SCAN_ROOT%"
echo   [INFO] Scan and parse will use this folder and its configured directory filters.
echo(

REM --- Step 2: Scan mode ---
echo [2/3] Select scan mode
echo(
echo   1 - Incremental (fast)  -- only new/changed files, for daily use
echo   2 - Full (slow)         -- rescan everything, for first use or data issues
echo(
choice /c 12 /n /m "Press 1 or 2: "
if errorlevel 2 (
    set SCAN_FLAG=--full
    set INDEX_FLAG=--full
    set PARSE_FLAG=--force
    echo   [OK] Full scan
) else (
    set SCAN_FLAG=--incremental
    set INDEX_FLAG=
    set PARSE_FLAG=
    echo   [OK] Incremental scan
)
echo(

REM --- Step 3: Run pipeline ---
echo [3/3] Starting pipeline...
echo   [INFO] Do not close this window while scanning.
echo(

REM --- Scan ---
echo [1/3] Scanning files...
.venv\Scripts\python.exe -m src.main scan --root "%SCAN_ROOT%" %SCAN_FLAG%

if errorlevel 1 (
    echo(
    echo [ERROR] Scan failed. Common causes:
    echo    - NAS is offline or network issue
    echo    - Selected folder does not exist or no permission
    echo    - NAS connections exhausted (wait 15-30 min then retry)
    echo(
    pause
    exit /b 1
)
echo   [OK] Scan complete.
echo(

REM --- Parse ---
echo [2/3] Parsing file metadata...
.venv\Scripts\python.exe -m src.main parse --root "%SCAN_ROOT%" %PARSE_FLAG%
if errorlevel 1 (
    echo   [!] Parse incomplete. Successful records will be indexed. Re-run Parse.bat to retry.
    set "PIPELINE_STATUS=1"
) else (
    echo   [OK] Parse complete.
)
echo(

echo Updating relations, classification and enabled search services...
.venv\Scripts\python.exe -m src.launcher update %INDEX_FLAG%
if errorlevel 1 (
    echo   [!] Update incomplete. Check the messages above.
    set "PIPELINE_STATUS=1"
)
echo(

REM --- Done ---
echo =============================================
if "%PIPELINE_STATUS%"=="0" (echo    Scan complete!) else (echo    Completed with warnings.)
echo(
echo    Refresh browser to see latest data.
echo(
if "%SCAN_FLAG%"=="--full" (
    echo    Full scan is slower, this is normal.
)
echo =============================================
echo(
pause
exit /b %PIPELINE_STATUS%
