@echo off
setlocal
title LabIndex Shiori -- Reset generated data
cd /d "%~dp0" || exit /b 1
echo This resets parsed metadata, automatic relations, and the search index if enabled.
echo File IDs, manual edits, exclusions and manually confirmed links are preserved.
echo Finish running scans, parses, indexing and relation jobs first. If enabled, keep Meilisearch running.
echo After reset, rescan to restore files and rebuild generated data.
choice /c YN /n /m "Reset generated data now? (Y/N): "
if not "%errorlevel%"=="1" exit /b 0

if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] Project Python environment is missing.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -m scripts.reset_generated --confirm --config "%~dp0config.yaml"
set "reset_status=%errorlevel%"
pause
exit /b %reset_status%
