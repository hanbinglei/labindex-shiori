@echo off
setlocal
set PYTHONUTF8=1
set "PIPELINE_STATUS=0"
title LabIndex Shiori -- Parse & Re-Index Tool
cd /d "%~dp0"

echo =============================================
echo    LabIndex Shiori  -  Parse  /  Re-Index
echo =============================================
echo(

set MEILI_PORT=7700

REM --- Check venv ---
if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] Virtual environment .venv not found.
    pause
    exit /b 1
)

echo  Choose mode:
echo(
echo   1 - Incremental parse  (fast, new files only)
echo   2 - Full re-parse      (--force, redo all files)
echo(
choice /c 12 /n /m "Press 1 or 2: "

if errorlevel 2 (
    set PARSE_FLAG=--force
    set INDEX_FLAG=--full
    echo   [OK] Full re-parse -- all files will be re-processed.
) else (
    set PARSE_FLAG=
    set INDEX_FLAG=
    echo   [OK] Incremental parse -- only new/changed files.
)
echo(

REM --- Step 1: Parse ---
echo [1/3] Parsing file metadata...
.venv\Scripts\python.exe -m src.main parse %PARSE_FLAG%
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

echo =============================================
if "%PIPELINE_STATUS%"=="0" (echo    Done!) else (echo    Completed with warnings.)
echo    Refresh browser to see indexed changes.
echo =============================================
echo(
pause
exit /b %PIPELINE_STATUS%