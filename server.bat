@echo off
setlocal
cd /d "%~dp0"

REM ---- Port configuration ----
REM Single source of truth: app\port.txt (default 8000 when missing/invalid).
REM Automatic fallback range when the configured port is taken by another program.
set "PORT_MIN=8000"
set "PORT_MAX=8009"
call :LOAD_PORT

REM ---- Version: app\version.json is the single source of truth ----
REM Same read as tools\build\build_windows.bat. The menu header shows
REM this value, so a version bump only edits app\version.json.
set "APP_VERSION=unknown"
for /f "usebackq delims=" %%V in (`powershell -NoProfile -ExecutionPolicy Bypass -Command "(Get-Content -LiteralPath 'app\version.json' -Raw | ConvertFrom-Json).version" 2^>nul`) do set "APP_VERSION=%%V"
echo %APP_VERSION%| findstr /r "^[0-9][0-9]*\.[0-9][0-9]*\.[0-9][0-9]*$" >nul
if errorlevel 1 set "APP_VERSION=unknown"

net session >nul 2>&1
if errorlevel 1 (set ISADMIN=Normal) else (set ISADMIN=Admin)

:MENU
call :LOAD_PORT
cls
echo ============================================================
echo  Inventory Server v%APP_VERSION% - Control Menu    [Running as: %ISADMIN%]
echo ============================================================
echo.
echo  [1] Install auto-start (starts with Windows)
echo  [2] Stop server now (keeps auto-start; use [5] to remove it)
echo  [3] Server status
echo  [4] Start server now (new window - keep it open)
echo  [5] Remove auto-start
echo  [6] Setup / repair dependencies (one time)
echo  [7] Open in browser (http://localhost:%APP_PORT%)
echo  [8] Change admin password
echo  [9] Change port (current: %APP_PORT%)
echo  [0] Exit
echo.
set "CHOICE="
(call )
set /p CHOICE="Select [0-9]: "
if errorlevel 1 exit /b 0
set "CHOICE=%CHOICE: =%"
if not defined CHOICE goto MENU
if "%CHOICE%"=="1" goto INSTALL
if "%CHOICE%"=="2" goto STOP
if "%CHOICE%"=="3" goto STATUS
if "%CHOICE%"=="4" goto START
if "%CHOICE%"=="5" goto UNINSTALL
if "%CHOICE%"=="6" goto SETUP
if "%CHOICE%"=="7" goto OPEN
if "%CHOICE%"=="8" goto PASSWD
if "%CHOICE%"=="9" goto SETPORT
if "%CHOICE%"=="0" exit /b 0
echo Invalid choice. Try again.
pause
goto MENU

:START
call :LOAD_PORT
set PYTHON="%~dp0venv\Scripts\python.exe"
if not exist %PYTHON% (
    echo ERROR: Python venv not found. Use option [6] Setup first.
    pause
    goto MENU
)
if not exist "venv\Scripts\uvicorn.exe" (
    echo ERROR: Dependencies are not installed. Use option [6] Setup first.
    pause
    goto MENU
)
if not exist "%~dp0app\main.py" (
    echo ERROR: app\main.py not found. server.bat must stay with the whole
    echo ERROR: project folder; copying server.bat alone is not enough.
    pause
    goto MENU
)
echo.
echo Checking port %APP_PORT% ...
call :RESOLVE_PORT Start 0
if "%R_RESULT%"=="OWN" goto START_ALREADY
if "%R_RESULT%"=="NONE" goto START_NONE
if not "%R_RESULT%"=="FREE" goto START_UNEXPECTED
if "%R_PORT%"=="%APP_PORT%" goto START_LAUNCH
echo [Inventory] Port %APP_PORT% is in use by another program.
echo [Inventory] Using free port %R_PORT% instead (range %PORT_MIN%-%PORT_MAX%).
echo [Inventory] *** This fallback port is for THIS SESSION ONLY: port.txt still says %APP_PORT%. ***
echo [Inventory] To make the new port permanent, use option [9] to change the port.
set "OLD_PORT=%APP_PORT%"
set "APP_PORT=%R_PORT%"
call :RESOLVE_PORT EnsureFirewall %R_PORT%
if "%R_FW%"=="OK" echo [Inventory] Firewall rule updated for the new port.
if "%R_FW%"=="NOADMIN" echo [Inventory] WARNING: firewall could not be updated (not Administrator). LAN clients may be blocked.
if "%R_FW%"=="FAIL" echo [Inventory] WARNING: firewall update failed. LAN clients may be blocked.
echo [Inventory] Tell clients the new address: http://inventory.local:%APP_PORT%
echo [Inventory] The auto-start task still uses port %OLD_PORT%;
echo [Inventory] run option [9] to change the port permanently.
goto START_LAUNCH
:START_ALREADY
echo [Inventory] The warehouse server is already running on port %R_PORT% (PID %R_PID%).
echo [Inventory] Not starting a second instance. Use option [3] for status,
echo [Inventory] or option [2] to stop it first.
pause
goto MENU
:START_NONE
echo [Inventory] ERROR: no free port in range %PORT_MIN%-%PORT_MAX%.
echo [Inventory] Close another program and retry.
pause
goto MENU
:START_UNEXPECTED
echo [Inventory] ERROR: unexpected port check result. Try again.
pause
goto MENU
:START_LAUNCH
echo.
echo ============================================================
echo  Inventory server is starting in a new window...
echo  Clients open:  http://inventory.local:%APP_PORT%
echo  (or this PC's IP on port %APP_PORT%)
echo  Use option [2] to stop it.
echo ============================================================
echo.
start "Inventory Server" /D "%~dp0app" %PYTHON% "%~dp0tools\server\run_server.py" --console --port %APP_PORT%
pause
goto MENU

:STOP
echo Stopping Inventory server processes...
call :RESOLVE_PORT Status 0
set "STOP_WAS_RUNNING="
if "%R_RESULT%"=="OWN" set "STOP_WAS_RUNNING=1"
REM v88 (D-minor-4): the install path goes into a single-quoted PowerShell
REM string below, so an apostrophe in it (C:\Users\O'Brien\...) would end
REM the string and break :STOP. Double every apostrophe first.
set "ROOTQ=%~dp0"
set "ROOTQ=%ROOTQ:'=''%"
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "$Root = '%ROOTQ%'.TrimEnd('\'); $pat = [regex]::Escape($Root); try { foreach ($n in @('InventoryServer','InventoryDemoServer')) { $t = Get-ScheduledTask -TaskName $n -ErrorAction SilentlyContinue; if ($t) { Stop-ScheduledTask -TaskName $n -ErrorAction SilentlyContinue; Write-Host '[Inventory] Automatic task instance stopped (task itself kept).' } } } catch { Write-Host '[Inventory] Could not stop the automatic task (access denied). Right-click server.bat and Run as administrator.' }; $procs = Get-CimInstance Win32_Process -Filter \"Name = 'python.exe' OR Name = 'pythonw.exe'\" | Where-Object { $_.CommandLine -and ($_.CommandLine -match '(?i)(uvicorn\s+main:app|run_server\.py)') -and ($_.CommandLine -match $pat) }; if (-not $procs) { Write-Host '[Inventory] No running server process found.' } else { foreach ($i in $procs) { try { $p = Get-Process -Id ([int]$i.ProcessId) -ErrorAction SilentlyContinue; if ($p) { $p.Kill(); Write-Host ('[Inventory] Stopped PID ' + $i.ProcessId) } } catch { Write-Host ('[Inventory] Could not stop PID ' + $i.ProcessId) } } }; Start-Sleep -Seconds 1; $l = Get-NetTCPConnection -LocalPort %APP_PORT% -State Listen -ErrorAction SilentlyContinue; if ($l) { Write-Host '[Inventory] WARNING: port %APP_PORT% is still in use.' } else { Write-Host '[Inventory] Port %APP_PORT% is free. Server stopped.' }"
REM Audit trail: a forced kill cannot write its own shutdown row.
if "%STOP_WAS_RUNNING%"=="1" "%~dp0venv\Scripts\python.exe" "%~dp0tools\server_events\log_event.py" stop %R_PORT% >nul 2>&1
echo.
echo [Inventory] Note: stopping the server does NOT delete the auto-start task.
echo [Inventory] The task stays registered and starts the server at the next Windows sign-in.
echo [Inventory] To run the server right now, use [4]. To delete the task, use [5].
pause
goto MENU

:STATUS
call :LOAD_PORT
REM Answer "is it running?" first: the task check below needs Administrator.
call :RESOLVE_PORT Status 0
if "%R_RESULT%"=="OWN" echo [Inventory] Server is RUNNING on port %R_PORT% (PID %R_PID%).
if "%R_RESULT%"=="FREE" echo [Inventory] Server is NOT running (port %APP_PORT% is free).
if "%R_RESULT%"=="FOREIGN" echo [Inventory] Port %APP_PORT% is used by another program.
if "%R_RESULT%"=="NONE" echo [Inventory] No free port found in range %PORT_MIN%-%PORT_MAX%.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\auto-server\status-server.ps1"
pause
goto MENU

:INSTALL
echo Installing auto-start (requires Administrator - approval window will pop up)...
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "Start-Process powershell -ArgumentList '-NoProfile -ExecutionPolicy Bypass -File \"%~dp0tools\auto-server\install-auto-server.ps1\"' -Verb RunAs -Wait"
schtasks /Query /TN InventoryServer >nul 2>&1
if errorlevel 1 (
    echo [Inventory] WARNING: could not confirm the auto-start task is installed.
    echo [Inventory] It may have failed, the approval may have been declined,
    echo [Inventory] or this window is not Administrator. Check with option [3] as Administrator.
) else (
    echo [Inventory] Auto-start task installed successfully.
)
pause
goto MENU

:UNINSTALL
echo Removing auto-start (requires Administrator - approval window will pop up)...
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "Start-Process powershell -ArgumentList '-NoProfile -ExecutionPolicy Bypass -File \"%~dp0tools\auto-server\uninstall-auto-server.ps1\"' -Verb RunAs -Wait"
set "UNINSTALL_LEFT="
schtasks /Query /TN InventoryServer >nul 2>&1
if not errorlevel 1 set "UNINSTALL_LEFT=1"
schtasks /Query /TN InventoryDemoServer >nul 2>&1
if not errorlevel 1 set "UNINSTALL_LEFT=1"
if defined UNINSTALL_LEFT (
    echo [Inventory] WARNING: an auto-start task is still registered.
    echo [Inventory] The approval may have been declined, or this window is not Administrator.
    echo [Inventory] Run option [5] again as Administrator.
) else (
    echo [Inventory] Auto-start task removed successfully.
)
pause
goto MENU

:SETUP
call :LOAD_PORT
echo Checking default port %APP_PORT% ...
call :RESOLVE_PORT Start 0
if "%R_RESULT%"=="OWN" goto SETUP_NOTE_OWN
if not "%R_RESULT%"=="FREE" goto SETUP_NOTE_NONE
if "%R_PORT%"=="%APP_PORT%" goto SETUP_PORT_OK
echo [Inventory] Port %APP_PORT% is in use by another program; setup will use free port %R_PORT%.
(echo %R_PORT%)>"%~dp0app\port.txt"
set "APP_PORT=%R_PORT%"
goto SETUP_PORT_OK
:SETUP_NOTE_OWN
echo [Inventory] Note: the server is already running on port %R_PORT% (PID %R_PID%). Setup continues anyway.
goto SETUP_PORT_OK
:SETUP_NOTE_NONE
echo [Inventory] WARNING: no free port in range %PORT_MIN%-%PORT_MAX%. Setup continues anyway.
:SETUP_PORT_OK
echo [Inventory] Port: %APP_PORT%
set "SETUP_PY=%~dp0venv\Scripts\python.exe"
if exist "%SETUP_PY%" goto SETUP_HAVE_VENV
REM No venv yet: find a Python to create it with. `python` first; the
REM `py` launcher second -- it ships with every standard CPython install
REM on Windows and is on PATH even when `python` itself is not (the
REM usual reason for "Python is not installed or not on PATH" on a
REM machine that does have Python). A variable set inside a
REM parenthesised block cannot be read back in the same block, so this
REM uses goto labels instead of an if-block.
set "SETUP_CMD=python"
python --version >nul 2>&1
if not errorlevel 1 goto SETUP_CHECK_VER
py -3 --version >nul 2>&1
if not errorlevel 1 (
    set "SETUP_CMD=py -3"
    goto SETUP_CHECK_VER
)
REM v80: neither `python` nor the `py` launcher is on PATH. Search the
REM standard install folders directly (per-user and all-users
REM python.org installs). Each candidate is run through the version
REM gate; the first one that passes wins. %ProgramFiles(x86)% is not
REM searched: its value contains parentheses, which would break the
REM for-list parsing.
for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python*" "%ProgramFiles%\Python*") do (
    if exist "%%D\python.exe" (
        "%%D\python.exe" "%~dp0tools\check_python.py" >nul 2>&1
        if not errorlevel 1 (
            set "SETUP_CMD="%%D\python.exe""
            goto SETUP_CHECK_VER
        )
    )
)
echo ERROR: Python is not installed or not on PATH.
echo ERROR: (Neither `python` nor the `py` launcher was found, and the
echo ERROR:  usual install folders contain no Python 3.10 or newer.)
echo ERROR: Install Python from python.org and tick "Add python.exe to PATH"
echo ERROR: during setup, then run option [6] again.
pause
goto MENU
:SETUP_CHECK_VER
REM v77: the version check lives in tools\check_python.py on purpose:
REM a findstr pattern would hard-code an upper bound (it could only
REM list the versions known today) while the script accepts every
REM future release >= 3.10.
%SETUP_CMD% "%~dp0tools\check_python.py" >nul 2>&1
if errorlevel 1 (
    echo ERROR: This version needs Python 3.10 or newer, but the Python on PATH is older.
    echo ERROR: Install Python 3.10 or newer from python.org and run option [6] again.
    pause
    goto MENU
)
echo Creating virtual environment...
%SETUP_CMD% -m venv "%~dp0venv"
if errorlevel 1 (
    echo ERROR: Could not create the virtual environment.
    pause
    goto MENU
)
:SETUP_HAVE_VENV
REM v77: the version check lives in tools\check_python.py (see above);
REM %PYVER% is only kept for the error message.
for /f "delims=" %%V in ('"%SETUP_PY%" --version 2^>^&1') do set "PYVER=%%V"
"%SETUP_PY%" "%~dp0tools\check_python.py" >nul 2>&1
if errorlevel 1 (
    echo ERROR: The virtual environment uses %PYVER%, but this version needs Python 3.10 or newer.
    echo ERROR: Delete the venv folder and run option [6] again with Python 3.10 or newer on PATH.
    pause
    goto MENU
)
echo Installing server dependencies...
if exist "%~dp0wheels\*.whl" (
  "%~dp0venv\Scripts\python.exe" -m pip install --no-index --find-links "%~dp0wheels" -r "%~dp0app\requirements.txt"
  if not errorlevel 1 goto SETUP_DEPS_DONE
  echo WARNING: offline install failed; retrying once ONLINE from PyPI...
)
"%~dp0venv\Scripts\python.exe" -m pip install -r "%~dp0app\requirements.txt"
if errorlevel 1 (
    echo ERROR: Dependency installation failed.
    pause
    goto MENU
)
:SETUP_DEPS_DONE
echo Setup complete. Use [4] for manual start or [1] for auto-start.
pause
goto MENU

:OPEN
call :LOAD_PORT
start http://localhost:%APP_PORT%
goto MENU

:PASSWD
if not exist "%~dp0venv\Scripts\python.exe" (
    echo ERROR: Python venv not found. Use option [6] Setup first.
    pause
    goto MENU
)
if not exist "%~dp0app\inventory.db" (
    echo ERROR: Database not found at app\inventory.db.
    pause
    goto MENU
)
"%~dp0venv\Scripts\python.exe" "%~dp0tools\password\reset_password.py"
pause
goto MENU

:SETPORT
call :LOAD_PORT
echo.
echo Current port: %APP_PORT%
call :RESOLVE_PORT Status 0
if "%R_RESULT%"=="FREE" echo Status: free.
if "%R_RESULT%"=="OWN" echo Status: in use by our warehouse server (PID %R_PID%).
if "%R_RESULT%"=="FOREIGN" echo Status: in use by another program.
echo.
echo Enter a port 1024-65535, empty = auto-pick a free port %PORT_MIN%-%PORT_MAX%, 0 = back.
set "NEWPORT="
set /p NEWPORT="New port: "
if errorlevel 1 goto MENU
set "NEWPORT=%NEWPORT: =%"
if not defined NEWPORT goto SETPORT_AUTO
if "%NEWPORT%"=="0" goto MENU
echo %NEWPORT%| findstr /r "^[0-9][0-9]*$" >nul
if errorlevel 1 goto SETPORT_BAD
if not "%NEWPORT:~5,1%"=="" goto SETPORT_RANGE
if %NEWPORT% LSS 1024 goto SETPORT_RANGE
if %NEWPORT% GTR 65535 goto SETPORT_RANGE
call :RESOLVE_PORT Check %NEWPORT%
if "%R_RESULT%"=="FREE" goto SETPORT_SAVE_MANUAL
if "%R_RESULT%"=="OWN" goto SETPORT_OWN
if "%R_RESULT%"=="FOREIGN" goto SETPORT_FOREIGN
goto SETPORT_UNEXPECTED
:SETPORT_BAD
echo [Inventory] ERROR: enter digits only, e.g. 8001.
pause
goto SETPORT
:SETPORT_RANGE
echo [Inventory] ERROR: port must be between 1024 and 65535.
pause
goto SETPORT
:SETPORT_OWN
if "%NEWPORT%"=="%APP_PORT%" goto SETPORT_SAME
echo [Inventory] Port %NEWPORT% is in use by our own warehouse server (PID %R_PID%).
echo [Inventory] Stop that instance first (option [2]), then retry.
pause
goto MENU
:SETPORT_FOREIGN
echo [Inventory] Port %NEWPORT% is in use by another program.
echo [Inventory] Pick another port, or leave empty for auto-pick.
pause
goto SETPORT
:SETPORT_UNEXPECTED
echo [Inventory] ERROR: unexpected port check result. Try again.
pause
goto MENU
:SETPORT_AUTO
call :RESOLVE_PORT Start 0
if "%R_RESULT%"=="FREE" goto SETPORT_SAVE_AUTO
if "%R_RESULT%"=="OWN" goto SETPORT_OWN_RUNNING
echo [Inventory] ERROR: no free port in range %PORT_MIN%-%PORT_MAX%.
echo [Inventory] Close another program and retry.
pause
goto MENU
:SETPORT_OWN_RUNNING
echo [Inventory] The warehouse server is already running on port %R_PORT% (PID %R_PID%).
echo [Inventory] Not starting a second instance. Use option [3] for status,
echo [Inventory] or option [2] to stop it first.
pause
goto MENU
:SETPORT_SAVE_AUTO
echo [Inventory] Auto-picked free port %R_PORT%.
set "NEW_SAVEPORT=%R_PORT%"
goto SETPORT_SAVE
:SETPORT_SAVE_MANUAL
set "NEW_SAVEPORT=%NEWPORT%"
goto SETPORT_SAVE
:SETPORT_SAVE
if "%NEW_SAVEPORT%"=="%APP_PORT%" goto SETPORT_SAME
set "OLD_SAVEPORT=%APP_PORT%"
(echo %NEW_SAVEPORT%)>"%~dp0app\port.txt"
set "APP_PORT=%NEW_SAVEPORT%"
echo [Inventory] Port set to %APP_PORT%.
REM Audit trail: the port change matters to every client, so record who/when.
"%~dp0venv\Scripts\python.exe" "%~dp0tools\server_events\log_event.py" port %OLD_SAVEPORT% %APP_PORT% >nul 2>&1
call :RESOLVE_PORT EnsureFirewall %APP_PORT%
if "%R_FW%"=="OK" goto SETPORT_FW_OK
if "%R_FW%"=="NOADMIN" goto SETPORT_FW_NOADMIN
echo [Inventory] WARNING: firewall update failed. LAN clients may be blocked.
goto SETPORT_TASK
:SETPORT_SAME
echo [Inventory] Port %APP_PORT% is already set. Nothing to do.
pause
goto MENU
:SETPORT_FW_OK
echo [Inventory] Firewall rule updated.
goto SETPORT_TASK
:SETPORT_FW_NOADMIN
echo [Inventory] WARNING: firewall could not be updated (not Administrator). LAN clients may be blocked.
goto SETPORT_TASK
:SETPORT_TASK
schtasks /Query /TN InventoryServer >nul 2>&1 & if errorlevel 1 schtasks /Query /TN InventoryDemoServer >nul 2>&1
if errorlevel 1 goto SETPORT_RESTART_NOTE
echo [Inventory] An auto-start task exists; updating it for the new port.
echo [Inventory] An Administrator approval window will pop up...
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "Start-Process powershell -ArgumentList '-NoProfile -ExecutionPolicy Bypass -File \"%~dp0tools\auto-server\install-auto-server.ps1\" -NoStart' -Verb RunAs -Wait"
echo [Inventory] If the approval was declined, run option [1] as Administrator later.
:SETPORT_RESTART_NOTE
echo [Inventory] Restart the server (option [2], then [4]) for the change to take effect.
pause
goto MENU

:LOAD_PORT
set "APP_PORT=8000"
REM for /f (not set /p): set /p keeps a trailing CR from the CRLF file.
if exist "%~dp0app\port.txt" for /f "usebackq delims=" %%P in ("%~dp0app\port.txt") do set "APP_PORT=%%P"
set "APP_PORT=%APP_PORT: =%"
echo %APP_PORT%| findstr /r "^[0-9][0-9]*$" >nul
if errorlevel 1 goto LOAD_PORT_DEFAULT
if not "%APP_PORT:~5,1%"=="" goto LOAD_PORT_DEFAULT
if %APP_PORT% LSS 1 goto LOAD_PORT_DEFAULT
if %APP_PORT% GTR 65535 goto LOAD_PORT_DEFAULT
exit /b 0
:LOAD_PORT_DEFAULT
set "APP_PORT=8000"
exit /b 0

:RESOLVE_PORT
set "R_RESULT="
set "R_PORT="
set "R_PID="
set "R_CONFIG="
set "R_FW="
set "R_MODE=%~1"
set "R_DESIRED=%~2"
if not defined R_MODE set "R_MODE=Start"
if not defined R_DESIRED set "R_DESIRED=0"
for /f "tokens=1* delims==" %%A in ('powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\auto-server\port-cli.ps1" -Mode %R_MODE% -Desired %R_DESIRED%') do (
  if "%%A"=="RESULT" set "R_RESULT=%%B"
  if "%%A"=="PORT" set "R_PORT=%%B"
  if "%%A"=="PID" set "R_PID=%%B"
  if "%%A"=="CONFIG" set "R_CONFIG=%%B"
  if "%%A"=="FW" set "R_FW=%%B"
)
exit /b 0
