@echo off
setlocal
chcp 65001 >nul
set PYTHONUTF8=1
cd /d "%~dp0"
if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" "cdz_gui.py" %*
) else if exist ".venv\Scripts\python.exe" (
    start "" ".venv\Scripts\python.exe" "cdz_gui.py" %*
) else (
    where pyw >nul 2>nul
    if not errorlevel 1 (
        start "" pyw "cdz_gui.py" %*
    ) else (
        start "" python "cdz_gui.py" %*
    )
)
exit /b 0
