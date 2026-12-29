@echo off
REM ==========================================================================
REM Inventory Project 3.8.35 -- build the Windows installer (setup.exe)
REM Run this file on the WINDOWS machine, from the project root checkout.
REM It does NOT build anything on Linux: ISCC.exe is Windows-only.
REM
REM Steps, in order:
REM   0) Reads the version from app\version.json (ONE source of truth),
REM      validates MAJOR.MINOR.PATCH, and checks that the .iss default
REM      agrees. The version is passed to ISCC with /DAppVersion=...
REM   1) DEVELOPMENT DATABASE: by default this is a development build, so
REM      it takes a consistent snapshot of app\inventory.db (SQLite backup
REM      API, WAL included) and passes /DShipDatabase=1: every install
REM      then starts with the developer's current users / parts /
REM      projects. Pass "freshdb" as the first argument (or use
REM      /DShipDatabase=0) for a RELEASE build, where no database ships
REM      and the app creates an empty one on first start.
REM   2) Checks: the Control Panel exists, the bundled Python installer
REM      exists with the expected SHA-256, the offline wheels cover
REM      requirements.txt, Inno Setup 6 or 7 is installed.
REM   3) Deletes __pycache__ folders so no .pyc ships in the installer.
REM   4) Compiles tools\build\InventoryProject.iss with ISCC.exe.
REM Output:
REM   tools\build\output\InventoryProject-Setup-<version>.exe
REM
REM Inno Setup is free. Official download page:
REM   https://jrsoftware.org/inno-setup/downloads
REM This script supports Inno Setup 6.7.4 and 7.1.1:
REM   https://github.com/jrsoftware/issrc/releases/download/is-6_7_4/innosetup-6.7.4.exe
REM   https://github.com/jrsoftware/issrc/releases/download/is-7_1_1/innosetup-7.1.1-x64.exe
REM Install it with the default options; ISCC.exe then lives at
REM   C:\Program Files (x86)\Inno Setup 6\ISCC.exe
REM   (Inno Setup 7 64-bit: C:\Program Files\Inno Setup 7\ISCC.exe)
REM No Python is needed at build time for the installer payload itself
REM (the bundled Python installer and the wheels\ folder are payload), but
REM the development-database snapshot above needs one usable Python 3 on
REM this machine: the project venv is preferred, then PATH "python".
REM "freshdb" builds skip that step and need no Python at all.
REM ==========================================================================
setlocal EnableDelayedExpansion
chcp 65001 >nul 2>&1

set "REPO=%~dp0..\.."
pushd "%REPO%" || (
  echo ERROR: cannot change to the project root.
  exit /b 1
)

REM ---- Build mode: ship the developer database, or a fresh empty one ----
REM Default = "shipdb" (development): the installer carries app\inventory.db
REM so every install/test starts with the current data. Use "freshdb" for a
REM release build: no database ships and the app creates an empty one.
set "SHIPDB=1"
if /I "%~1"=="freshdb" set "SHIPDB=0"
if /I "%~1"=="shipdb" set "SHIPDB=1"
if not "%~1"=="" if /I not "%~1"=="freshdb" if /I not "%~1"=="shipdb" (
  echo ERROR: unknown argument "%~1". Use "shipdb" ^(default^) or "freshdb".
  popd
  exit /b 1
)

REM ---- 0) Version: app\version.json is the only place a human edits ----
set "VERSION="
for /f "usebackq delims=" %%V in (`powershell -NoProfile -ExecutionPolicy Bypass -Command "(Get-Content -LiteralPath 'app\version.json' -Raw | ConvertFrom-Json).version" 2^>nul`) do set "VERSION=%%V"
if not defined VERSION (
  echo ERROR: could not read "version" from app\version.json.
  popd
  exit /b 1
)
powershell -NoProfile -Command "if ('!VERSION!' -notmatch '^\d+\.\d+\.\d+$') { exit 1 }"
if errorlevel 1 (
  echo ERROR: version "!VERSION!" in app\version.json is not MAJOR.MINOR.PATCH.
  popd
  exit /b 1
)
powershell -NoProfile -Command "if (-not (Select-String -LiteralPath 'tools\build\InventoryProject.iss' -Pattern ('#define AppVersion .' + [regex]::Escape('!VERSION!') + '.$') -Quiet)) { exit 1 }"
if errorlevel 1 (
  echo ERROR: the AppVersion default in InventoryProject.iss is not !VERSION!.
  echo Fix the #define AppVersion line in the .iss, then rerun this file.
  popd
  exit /b 1
)

echo ============================================================
echo Inventory Project !VERSION! -- installer build
echo ============================================================
echo.

echo [1/7] Checking versions...
echo OK: app\version.json and the .iss both say !VERSION!.
echo.

REM ---- 1) Development database snapshot (ShipDatabase) --------------------
if "!SHIPDB!"=="1" (
  if not exist "app\inventory.db" (
    echo ERROR: app\inventory.db not found, so there is no data to ship.
    echo Run the app once so it creates the database, or build with "freshdb".
    popd
    exit /b 1
  )
  set "PYEXE="
  if exist "venv\Scripts\python.exe" set "PYEXE=venv\Scripts\python.exe"
  if not defined PYEXE (
    for /f "usebackq delims=" %%P in (`where python 2^>nul`) do if not defined PYEXE set "PYEXE=%%P"
  )
  if not defined PYEXE (
    echo ERROR: no Python found for the database snapshot.
    echo Looked for venv\Scripts\python.exe and "python" on PATH.
    echo Install Python, or build with "freshdb" for a release installer.
    popd
    exit /b 1
  )
  echo [2/7] Snapshotting app\inventory.db for this installer...
  "!PYEXE!" "tools\build\snapshot_db.py" "app\inventory.db" "tools\build\inventory.ship.db"
  if errorlevel 1 (
    echo ERROR: the database snapshot failed. Nothing was compiled.
    popd
    exit /b 1
  )
  echo OK: tools\build\inventory.ship.db written; this install carries the data.
  echo.
) else (
  echo [2/7] Release mode ^(freshdb^): no database will be installed...
  if exist "tools\build\inventory.ship.db" del /q "tools\build\inventory.ship.db"
  echo OK: the app will create an empty database on its first start.
  echo.
)

REM ---- 2) Required source files -----------------------------------------
echo [3/7] Checking required files...
if not exist "app\main.py" (
  echo ERROR: app\main.py not found. Run this file from the project root.
  popd
  exit /b 1
)
if not exist "server.bat" (
  echo ERROR: server.bat not found. Run this file from the project root.
  popd
  exit /b 1
)
if not exist "tools\control_panel\control_panel.pyw" (
  echo ERROR: tools\control_panel\control_panel.pyw not found.
  echo The Control Panel is built in parallel; it must be in the tree
  echo before the installer can be compiled.
  popd
  exit /b 1
)
if not exist "tools\build\setup_venv.bat" (
  echo ERROR: tools\build\setup_venv.bat not found.
  echo The installer runs it after the bundled Python step to create
  echo the venv and install the offline wheels.
  popd
  exit /b 1
)
echo OK: main.py, server.bat, control_panel.pyw and setup_venv.bat are present.
echo.

REM ---- 3) Bundled Python installer + offline wheels ----------------------
echo [4/7] Checking the bundled Python installer and the offline wheels...
if not exist "tools\build\python-3.14.10-amd64.exe" (
  echo ERROR: tools\build\python-3.14.10-amd64.exe not found.
  echo Download it from python.org and put it next to the .iss:
  echo https://www.python.org/ftp/python/3.14.10/python-3.14.10-amd64.exe
  echo Expected SHA-256:
  echo 92480239264744fe0386a1bd8275786fefa126e3129e56a68e22b52c73329965
  popd
  exit /b 1
)
REM PowerShell Get-FileHash, not certutil: certutil's output is localised
REM (the old findstr filters only matched English Windows).
set "PYHASH="
for /f "usebackq delims=" %%H in (`powershell -NoProfile -ExecutionPolicy Bypass -Command "(Get-FileHash -Algorithm SHA256 -LiteralPath 'tools\build\python-3.14.10-amd64.exe').Hash" 2^>nul`) do set "PYHASH=%%H"
if /I not "!PYHASH!"=="92480239264744fe0386a1bd8275786fefa126e3129e56a68e22b52c73329965" (
  echo ERROR: python-3.14.10-amd64.exe has an unexpected SHA-256:
  echo !PYHASH!
  echo Expected:
  echo 92480239264744fe0386a1bd8275786fefa126e3129e56a68e22b52c73329965
  echo Re-download it from python.org and rerun this file.
  popd
  exit /b 1
)
echo OK: bundled Python installer present, SHA-256 matches.
set "WHEELCOUNT=0"
for %%W in ("wheels\*.whl") do set /A WHEELCOUNT+=1
if !WHEELCOUNT! LSS 22 (
  echo ERROR: wheels\ holds only !WHEELCOUNT! .whl files ^(need at least 22:
  echo every pin in app\requirements.txt, Windows x64 / cp314^).
  echo Rebuild the wheels folder ^(see wheels\README.md^) and rerun.
  popd
  exit /b 1
)
echo OK: wheels\ holds !WHEELCOUNT! .whl files.
findstr /C:"python-3.14.10-amd64.exe" "tools\build\InventoryProject.iss" >nul 2>&1
if errorlevel 1 (
  echo ERROR: the .iss does not reference python-3.14.10-amd64.exe.
  popd
  exit /b 1
)
REM find, not findstr: findstr treats backslash sequences as regex
REM escapes even with /L (the 3.4.2 bug).
find /I "..\..\wheels" "tools\build\InventoryProject.iss" >nul 2>&1
if errorlevel 1 (
  echo ERROR: the .iss does not reference the wheels folder.
  popd
  exit /b 1
)
echo OK: the .iss references the Python installer and the wheels folder.
echo.

REM ---- 4) Inno Setup ------------------------------------------------------
echo [5/7] Looking for Inno Setup 6 or 7 (ISCC.exe)...
set "ISCC="
if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if exist "%ProgramFiles(x86)%\Inno Setup 7\ISCC.exe" set "ISCC=%ProgramFiles(x86)%\Inno Setup 7\ISCC.exe"
if exist "%ProgramFiles%\Inno Setup 7\ISCC.exe" set "ISCC=%ProgramFiles%\Inno Setup 7\ISCC.exe"
if not defined ISCC (
  echo ERROR: Inno Setup 6 or 7 is not installed. ISCC.exe was not found.
  echo Install it first -- it is free. Official download page:
  echo https://jrsoftware.org/inno-setup/downloads
  echo Direct file for Inno Setup 6.7.4:
  echo https://github.com/jrsoftware/issrc/releases/download/is-6_7_4/innosetup-6.7.4.exe
  echo Direct file for Inno Setup 7.1.1 ^(64-bit^):
  echo https://github.com/jrsoftware/issrc/releases/download/is-7_1_1/innosetup-7.1.1-x64.exe
  echo Install with the default options, then rerun this file.
  start "" "https://jrsoftware.org/inno-setup/downloads"
  popd
  exit /b 1
)
echo OK: ISCC.exe found:
echo !ISCC!
echo.

REM ---- 5) Clean __pycache__ so no .pyc ships ------------------------------
echo [6/7] Removing __pycache__ folders...
for /d /r "%REPO%" %%D in (__pycache__) do @if exist "%%D" rd /s /q "%%D" 2>nul
echo OK: __pycache__ removed.
echo.

REM ---- 6) Compile -----------------------------------------------------------
echo [7/7] Compiling the installer with ISCC.exe...
if not exist "tools\build\output" mkdir "tools\build\output"
"!ISCC!" /DAppVersion=!VERSION! /DShipDatabase=!SHIPDB! "%REPO%\tools\build\InventoryProject.iss"
if errorlevel 1 (
  echo ERROR: ISCC.exe failed. Read its error above and fix the .iss.
  popd
  exit /b 1
)
echo.
set "OUTEXE=tools\build\output\InventoryProject-Setup-!VERSION!.exe"
if not exist "!OUTEXE!" (
  echo ERROR: ISCC.exe reported success but the output file is missing:
  echo !OUTEXE!
  popd
  exit /b 1
)
for %%F in ("!OUTEXE!") do echo Built: %%~fF (%%~zF bytes)
set "OUTHASH="
for /f "usebackq delims=" %%H in (`powershell -NoProfile -ExecutionPolicy Bypass -Command "(Get-FileHash -Algorithm SHA256 -LiteralPath '!OUTEXE!').Hash" 2^>nul`) do set "OUTHASH=%%H"
echo SHA-256: !OUTHASH!
echo.
REM The development database was only an input to this compile: the
REM setup.exe now carries it. Remove it from the tree so 6 MB of real
REM warehouse data is never zipped, uploaded or picked up by the in-app
REM updater by accident.
if "!SHIPDB!"=="1" if exist "tools\build\inventory.ship.db" (
  del /q "tools\build\inventory.ship.db"
  echo OK: tools\build\inventory.ship.db removed; the setup.exe carries the data.
  echo.
)
echo ============================================================
echo Done. Test it on a Windows machine (see tools\build\README.md):
echo - fresh install on a machine with NO Python, no internet if
echo   you want to prove the offline path, install over an old
echo   install, uninstall.
echo ============================================================
popd
exit /b 0
