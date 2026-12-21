@echo off
setlocal
cd /d "%~dp0"
if exist "dist\VeraNOC\VeraNOC.exe" (
    start "" "dist\VeraNOC\VeraNOC.exe"
    exit /b 0
)
if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" "%~dp0vera.py"
    exit /b 0
)
python "%~dp0vera.py"
if errorlevel 1 pause
