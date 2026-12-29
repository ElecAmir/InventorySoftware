@echo off
REM ==========================================================================
REM Inventory Project -- open the app in the browser
REM Installed by InventoryProject-Setup-3.8.35.exe to
REM   %LOCALAPPDATA%\InventoryProject\tools\build\open_app.bat
REM
REM The port is read from app\port.txt (single source of truth, default
REM 8000 when the file is missing). A fixed shortcut URL would be wrong
REM whenever the user changed the port with server.bat [9], so this small
REM script reads the port first and then opens the browser.
REM If the server is not running yet, the browser shows a connection
REM error -- start the server first (Control Panel, or server.bat [4]).
REM Opens in the browser app window (Edge/Chrome --app) when one is
REM available: a standalone window like an installed PWA, but the
REM port is re-read on every launch -- a browser-installed PWA would
REM freeze the port in its start URL at install time.
REM ==========================================================================
setlocal
set "ROOT=%~dp0..\.."
set "PORT=8000"
if exist "%ROOT%\app\port.txt" (
  for /f "usebackq delims=" %%P in ("%ROOT%\app\port.txt") do set "PORT=%%P"
)
set "PORT=%PORT: =%"
REM port.txt is user-editable: a corrupt value must not produce a broken URL.
if not defined PORT set "PORT=8000"
echo %PORT%| findstr /r "^[0-9][0-9]*$" >nul
if errorlevel 1 set "PORT=8000"
if not "%PORT:~5,1%"=="" set "PORT=8000"
if %PORT% LSS 1 set "PORT=8000"
if %PORT% GTR 65535 set "PORT=8000"
echo Opening http://127.0.0.1:%PORT% in your browser...
set "EDGE=%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"
if not exist "%EDGE%" set "EDGE=%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"
set "CHROME=%ProgramFiles%\Google\Chrome\Application\chrome.exe"
if not exist "%CHROME%" set "CHROME=%LocalAppData%\Google\Chrome\Application\chrome.exe"
if exist "%EDGE%" (
  start "" "%EDGE%" --app=http://127.0.0.1:%PORT%
  exit /b 0
)
if exist "%CHROME%" (
  start "" "%CHROME%" --app=http://127.0.0.1:%PORT%
  exit /b 0
)
start "" "http://127.0.0.1:%PORT%"
exit /b 0
