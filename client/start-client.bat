@echo off
cd /d "%~dp0.."
if not exist "venv\Scripts\python.exe" (
    echo ERROR: Client discovery environment is not installed on this machine.
    echo Run setup-client.bat once (in this folder), then start this file again.
    pause
    exit /b 1
)
echo Searching for the inventory server on this network...
"venv\Scripts\python.exe" "%~dp0client_discover.py"
pause
