@echo off
REM Launcher for the vendor license tool (v3.5.2). Double-click to run.
REM ابزار صدور لایسنس را باز می‌کند؛ برای اجرا دوبار کلیک کنید.
chcp 65001 >nul
cd /d "%~dp0"
set "PY="
if exist "%~dp0..\..\venv\Scripts\python.exe" set "PY=%~dp0..\..\venv\Scripts\python.exe"
if not defined PY (
  py -3 -c "import sys; sys.exit(0)" >nul 2>&1
  if not errorlevel 1 set "PY=py"
)
if not defined PY (
  python --version >nul 2>&1
  if not errorlevel 1 set "PY=python"
)
if not defined PY (
  echo ERROR: Python پیدا نشد. پایتون 3.10 یا جدیدتر را نصب کنید.
  pause
  exit /b 1
)
"%PY%" "%~dp0vendor_tool.py"
if errorlevel 1 pause
