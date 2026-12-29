@echo off
REM ==========================================================================
REM Inventory Project 3.8.35 -- create the venv + install deps OFFLINE
REM Run by the Inno Setup installer ([Run], after the bundled Python step)
REM and usable by hand:  setup_venv.bat [install-root] [--online]
REM (no argument = the project root, two levels above this file)
REM
REM What it does, in order:
REM   1) Finds a usable Python (>= 3.10, 64-bit, with venv):
REM        a) %LOCALAPPDATA%\Programs\Python\Python*   (bundled / per-user)
REM        b) python.exe on PATH
REM        c) the py launcher: py -3
REM        d) %ProgramFiles%\Python*
REM      Every candidate is gated by tools\check_python.py.
REM   2) Creates venv\ if missing. If "python -m venv" fails while
REM      bootstrapping pip (ensurepip), it retries ensurepip once and
REM      then falls back to the base interpreter's pip.
REM   3) Skips the pip install only when venv\requirements.sha256
REM      matches app\requirements.txt AND uvicorn imports -- so an
REM      upgrade that adds a dependency is never silently skipped.
REM   4) Installs the pinned dependencies OFFLINE from wheels\.
REM      The online retry from PyPI runs ONLY with --online: a silent
REM      fallback used to hide a broken wheels folder and pull
REM      unpinned versions from the internet.
REM Exit code 0 = venv ready, 1 = failed (the message says why).
REM ==========================================================================
setlocal EnableDelayedExpansion
chcp 65001 >nul 2>&1

set "ROOT=%~1"
if "%ROOT%"=="" set "ROOT=%~dp0..\.."
set "ONLINE=0"
if /I "%~2"=="--online" set "ONLINE=1"

pushd "%ROOT%" || (
  echo ERROR: cannot change to the install root: %ROOT%
  exit /b 1
)

echo ============================================================
echo Inventory Project -- venv setup (offline wheels first)
echo Root: %CD%
echo ============================================================
echo.

set "VENVPY=%CD%\venv\Scripts\python.exe"
set "REQ=%CD%\app\requirements.txt"
set "WHEELS=%CD%\wheels"
set "HASHFILE=%CD%\venv\requirements.sha256"

REM ---- 1) Find a base Python (>= 3.10, 64-bit, venv-capable) --------------
set "PYCMD="
set "PYARG="
for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python*") do (
  if exist "%%D\python.exe" if not defined PYCMD (
    "%%D\python.exe" "%CD%\tools\check_python.py" >nul 2>&1
    if not errorlevel 1 set "PYCMD="%%D\python.exe""
  )
)
if not defined PYCMD (
  for /f "delims=" %%P in ('where python.exe 2^>nul') do if not defined PYCMD set "PYCMD="%%P""
)
if not defined PYCMD (
  for /f "delims=" %%P in ('where py.exe 2^>nul') do if not defined PYCMD (
    set "PYCMD="%%P""
    set "PYARG=-3"
  )
)
if not defined PYCMD for /d %%D in ("%ProgramFiles%\Python*") do (
  if exist "%%D\python.exe" if not defined PYCMD (
    "%%D\python.exe" "%CD%\tools\check_python.py" >nul 2>&1
    if not errorlevel 1 set "PYCMD="%%D\python.exe""
  )
)
if not defined PYCMD (
  echo ERROR: No usable Python was found on this computer.
  echo A 64-bit Python 3.10 or newer with the venv module is required.
  echo The installer normally installs Python 3.14.10 first; if you see
  echo this message, run InventoryProject-Setup again, or install Python
  echo from python.org ^(tick "Add python.exe to PATH"^), then rerun.
  goto :fail
)

%PYCMD% %PYARG% "%CD%\tools\check_python.py" >nul 2>&1
if errorlevel 1 (
  echo ERROR: The Python that was found is older than 3.10, is 32-bit,
  echo or has no venv module. Install a standard 64-bit Python 3.10+
  echo from python.org and rerun this file.
  goto :fail
)
echo Using Python: %PYCMD% %PYARG%

REM pip only needs the system directories. On one Windows machine a PATH
REM entry was an untrusted mount point and pip died with WinError 448 when
REM started by Inno (a normal shell tolerated it). A minimal PATH removes
REM that class of failure without touching the user's environment.
set "PATH=%SystemRoot%\system32;%SystemRoot%;%SystemRoot%\System32\Wbem"

REM ---- 2) Create the venv; repair pip if ensurepip failed ----------------
if exist "%VENVPY%" goto :have_venv
  echo Creating the virtual environment ^(venv\^)...
%PYCMD% %PYARG% -m venv "%CD%\venv"
if not errorlevel 1 goto :have_venv
echo WARNING: venv creation reported an error; retrying the pip bootstrap...
if exist "%VENVPY%" "%VENVPY%" -m ensurepip --upgrade --default-pip
if not errorlevel 1 goto :have_venv
echo WARNING: ensurepip failed; installing pip with the base interpreter...
if not exist "%VENVPY%" goto :venv_failed
%PYCMD% %PYARG% -m pip --python "%VENVPY%" install --upgrade pip
if errorlevel 1 goto :venv_failed
goto :have_venv
:venv_failed
echo ERROR: Creating venv\ failed. Delete the venv folder and rerun;
echo if it keeps failing, install Python from python.org and retry.
goto :fail
:have_venv
echo OK: venv\ is available.

"%VENVPY%" -c "import struct; raise SystemExit(0 if struct.calcsize('P') == 8 else 1)" >nul 2>&1
if errorlevel 1 (
  echo ERROR: The venv\ folder was created by a 32-bit Python.
  echo The server wheels are 64-bit only. Delete venv\ and rerun with a
  echo 64-bit Python.
  goto :fail
)

REM ---- 3) Skip pip only when requirements.txt AND imports still match ----
set "REQHASH="
for /f "delims=" %%H in ('"%VENVPY%" "%CD%\tools\hash_file.py" "%REQ%" 2^>nul') do set "REQHASH=%%H"
set "OLDHASH="
if exist "%HASHFILE%" set /p OLDHASH=<"%HASHFILE%"
if not defined REQHASH goto :install_deps
if not defined OLDHASH goto :install_deps
if /I not "%REQHASH%"=="%OLDHASH%" goto :install_deps
"%VENVPY%" -c "import uvicorn" >nul 2>&1
if errorlevel 1 goto :install_deps
  echo OK: dependencies already installed in venv\ ^(uvicorn imports^).
echo Nothing to do.
goto :success

REM ---- 4) Install dependencies: offline first, online only on request -----
:install_deps
if not exist "%REQ%" (
  echo ERROR: %REQ% was not found.
  goto :fail
)
if not exist "%WHEELS%\*.whl" goto :install_online
REM The offline wheels are version-specific (cp314 in this release). A
REM venv made by another minor version can look healthy yet fail on the
REM binary wheels with a cryptic pip error -- say it plainly instead.
dir /b "%WHEELS%\*.whl" 2>nul | findstr /I /C:"cp314" >nul
if not errorlevel 1 (
  "%VENVPY%" -c "import sys; raise SystemExit(0 if sys.version_info[:2] == (3, 14) else 1)" >nul 2>&1
  if errorlevel 1 (
    echo ERROR: the offline wheels are built for Python 3.14, but venv\ uses:
    "%VENVPY%" --version
    echo Install Python 3.14 ^(the bundled installer does this^) and rerun.
    goto :fail
  )
)
  echo Installing dependencies OFFLINE from wheels\ ^(no internet^)...
"%VENVPY%" -m pip install --disable-pip-version-check --no-index --find-links "%WHEELS%" -r "%REQ%"
if not errorlevel 1 goto :deps_installed
echo WARNING: The offline install failed.
:install_online
if "%ONLINE%"=="1" goto :do_online
echo ERROR: Dependencies are not installed and the online retry is off.
echo Fix the wheels\ folder, or run this file with --online on a
echo machine with internet.
goto :fail
:do_online
echo Installing dependencies ONLINE from PyPI ^(--online was requested^)...
"%VENVPY%" -m pip install --disable-pip-version-check -r "%REQ%"
if errorlevel 1 (
    echo ERROR: Installing dependencies failed ^(offline and online^).
  goto :fail
)
:deps_installed
"%VENVPY%" -c "import uvicorn, fastapi, sqlalchemy" >nul 2>&1
if errorlevel 1 (
  echo ERROR: pip reported success but the server packages do not import.
  echo Run this file again; if it keeps failing, delete venv\ and retry.
  goto :fail
)
set "REQHASH="
for /f "delims=" %%H in ('"%VENVPY%" "%CD%\tools\hash_file.py" "%REQ%" 2^>nul') do set "REQHASH=%%H"
if defined REQHASH (
  >"%HASHFILE%" echo !REQHASH!
)
echo OK: dependencies installed.

:success
popd
exit /b 0

:fail
popd
exit /b 1
