@echo off
REM ==========================================================================
REM Inventory Project -- Control Panel launcher
REM Installed by InventoryProject-Setup-3.8.34.exe to
REM   %LOCALAPPDATA%\InventoryProject\tools\build\launch_control_panel.bat
REM
REM Python lookup order (first match wins):
REM   1) the install's own venv:  <install>\venv\Scripts\pythonw.exe
REM      (created by the installer itself in 3.4.0 -- the normal state)
REM   2) the bundled Python: %LOCALAPPDATA%\Programs\Python\Python314
REM      (installed by setup.exe when no Python >= 3.10 was found)
REM   3) pythonw.exe on PATH (a system Python install)
REM   4) the py launcher:    py -3  (runs .pyw files with pythonw.exe)
REM If none is found, print a plain error and wait for a keypress instead
REM of failing silently. (Embedded Python is NOT used: the embeddable
REM 3.14.10 zip ships no tkinter, so the Tkinter Control Panel cannot run
REM under it. See tools\build\README.md.)
REM ==========================================================================
setlocal
set "ROOT=%~dp0..\.."
set "PANEL=%ROOT%\tools\control_panel\control_panel.pyw"

if not exist "%PANEL%" (
  echo ERROR: control_panel.pyw was not found.
  echo Expected: %PANEL%
  echo Reinstall Inventory Project, or run server.bat instead.
  pause
  exit /b 1
)

if exist "%ROOT%\venv\Scripts\pythonw.exe" (
  start "" "%ROOT%\venv\Scripts\pythonw.exe" "%PANEL%"
  exit /b 0
)

if exist "%LOCALAPPDATA%\Programs\Python\Python314\pythonw.exe" (
  start "" "%LOCALAPPDATA%\Programs\Python\Python314\pythonw.exe" "%PANEL%"
  exit /b 0
)

where pythonw.exe >nul 2>&1
if not errorlevel 1 (
  start "" pythonw.exe "%PANEL%"
  exit /b 0
)

where py.exe >nul 2>&1
if not errorlevel 1 (
  start "" py.exe -3 "%PANEL%"
  exit /b 0
)

echo ERROR: Python was not found on this computer.
echo Reinstall Inventory Project (setup.exe installs Python 3.14.10
echo itself when none is found), or install Python 3.10 or newer
echo from python.org (tick "Add python.exe to PATH" during setup),
echo then run server.bat and choose [6] Setup once.
pause
exit /b 1
