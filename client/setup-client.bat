@echo off
cd /d "%~dp0.."
set "PYTHON=%~dp0..\venv\Scripts\python.exe"
if not exist "%PYTHON%" (
    echo Creating client discovery environment...
    python -m venv "%~dp0..\venv"
    if errorlevel 1 (
        echo ERROR: Could not create the virtual environment.
        pause
        exit /b 1
    )
)
echo Installing discovery dependency once...
"%PYTHON%" -m pip install zeroconf==0.151.3
if errorlevel 1 (
    echo ERROR: Discovery dependency installation failed.
    pause
    exit /b 1
)
echo Client setup complete. Run start-client.bat (in this folder) to discover the server.
pause