@echo off
setlocal
chcp 65001 >nul
set PYTHONUTF8=1
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" "cdz.py" %*
) else (
    where py >nul 2>nul
    if not errorlevel 1 (
        py "cdz.py" %*
    ) else (
        python "cdz.py" %*
    )
)
exit /b %errorlevel%
