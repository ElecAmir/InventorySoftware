#Requires -Version 5.1
[CmdletBinding()]
param([switch]$NoStart)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$Root = Split-Path -Parent (Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path))
$TaskName = 'InventoryServer'
$LegacyTaskName = 'InventoryDemoServer'
# Drop the legacy demo-named task if it still exists (best-effort migration).
try { Unregister-ScheduledTask -TaskName $LegacyTaskName -Confirm:$false -ErrorAction SilentlyContinue } catch {}
function Say([string]$Text) { Write-Host "[Inventory] $Text" }
function Fail([string]$Text) { Write-Error $Text; exit 1 }
. (Join-Path $PSScriptRoot 'port-lib.ps1')
# Default 8000 first; if it is taken by another program, the first free port
# in 8000-8009 is used. If our own server holds it, the task/firewall are
# synced but no second instance is started.
$decide = Find-AppPort -Root $Root
$skipStart = $false
if ($decide.Status -eq 'OWN') {
    $Port = $decide.Port
    $skipStart = $true
} elseif ($decide.Status -eq 'FREE') {
    $Port = $decide.Port
    $saved = Read-ConfiguredPort $Root
    if ($Port -ne $saved) {
        Write-ConfiguredPort $Root $Port
        Say "Port $saved is in use by another program; using free port $Port instead."
    }
} else {
    Fail "No free port in range $PORT_RANGE_MIN-$PORT_RANGE_MAX. Close another program and retry."
}
$LogDir = Join-Path $Root 'logs'
$LogFile = Join-Path $LogDir 'server.log'
$Python = Join-Path $Root 'venv\Scripts\python.exe'
$Uvicorn = Join-Path $Root 'venv\Scripts\uvicorn.exe'
$Requirements = Join-Path $Root 'app\requirements.txt'
$Main = Join-Path $Root 'app\main.py'
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

if (-not (Test-Path $Main)) { Fail "main.py was not found in $Root" }
if (-not (Test-Path $Requirements)) { Fail "requirements.txt was not found in $Root" }

$SystemPython = $null
$PythonCandidates = @()
$PyLauncher = Get-Command py.exe -ErrorAction SilentlyContinue
if ($PyLauncher) { $PythonCandidates += @{ Path = $PyLauncher.Source; Args = @('-3') } }
$PythonCommand = Get-Command python.exe -ErrorAction SilentlyContinue
if ($PythonCommand) { $PythonCandidates += @{ Path = $PythonCommand.Source; Args = @() } }
$LocalPython = Join-Path $env:LocalAppData 'Programs\Python\Python310\python.exe'
if (Test-Path $LocalPython) { $PythonCandidates += @{ Path = $LocalPython; Args = @() } }
$LocalPython = Join-Path $env:LocalAppData 'Programs\Python\Python311\python.exe'
if (Test-Path $LocalPython) { $PythonCandidates += @{ Path = $LocalPython; Args = @() } }
foreach ($candidate in $PythonCandidates) {
    try {
        $probe = & $candidate.Path @($candidate.Args) -c "import sys; print(sys.version_info[0], sys.version_info[1])" 2>$null
        # v88 (D-M4): the app's floor is Python 3.10 with no upper bound
        # (tools/check_python.py) -- the old probe rejected 3.10 and 4.x.
        if ($LASTEXITCODE -eq 0 -and ($probe -match '^3\s+(10|1[1-9]|[2-9][0-9])$' -or $probe -match '^[4-9]\s+\d+$' -or $probe -match '^[1-9][0-9]+\s+\d+$')) {
            $SystemPython = $candidate
            break
        }
    } catch {}
}
if (-not $SystemPython) {
    Fail 'A real Python 3.10+ installation was not found. Install Python from python.org, enable the Python launcher, and retry. The Microsoft Store app alias is not sufficient.'
}

function Invoke-SystemPython([string[]]$Arguments) {
    & $SystemPython.Path @($SystemPython.Args) @Arguments
    if ($LASTEXITCODE -ne 0) { Fail "Python command failed with exit code $LASTEXITCODE." }
}

function New-Venv() {
    Say 'Creating Python virtual environment on this computer...'
    & $SystemPython.Path @($SystemPython.Args) -m venv (Join-Path $Root 'venv')
    if ($LASTEXITCODE -ne 0) { Fail 'Could not create the virtual environment.' }
}

# A venv is machine-specific and must never be copied between computers.
# Validate the interpreter instead of trusting that the folder exists.
# v88 (D-M4): the gate is the app's own -- Python >= 3.10
# (tools/check_python.py). A working 3.10 venv used to fail this check
# and get quarantined to venv.invalid.<timestamp> and rebuilt.
$VenvIsUsable = $false
if (Test-Path $Python) {
    try {
        & $Python -c "import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)" 2>$null
        $VenvIsUsable = ($LASTEXITCODE -eq 0)
    } catch { $VenvIsUsable = $false }
}
if (-not $VenvIsUsable) {
    if (Test-Path (Join-Path $Root 'venv')) {
        $Quarantine = Join-Path $Root ('venv.invalid.' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
        Say 'The existing virtual environment belongs to another computer or is incomplete.'
        Say "Moving it aside to $Quarantine"
        Move-Item -LiteralPath (Join-Path $Root 'venv') -Destination $Quarantine -Force
    }
    New-Venv
}

if (-not (Test-Path $Uvicorn)) {
    Say 'Installing server dependencies (one time)...'
    & $Python -m pip install -r $Requirements
    if ($LASTEXITCODE -ne 0) { Fail 'Dependency installation failed.' }
}

if (-not (Test-Path $Uvicorn)) { Fail 'uvicorn was not installed.' }

# Limit the daily server task to the local application directory and do not copy the DB.
$AppDir = Join-Path $Root 'app'
$Runner = Join-Path $Root 'tools\server\run_server.py'
# The launcher reads the port from app\port.txt at start and caps
# logs\server.log through a rotating handler.
$Action = New-ScheduledTaskAction -Execute $Python -Argument "`"$Runner`"" -WorkingDirectory $AppDir
$Trigger = New-ScheduledTaskTrigger -AtStartup -RandomDelay (New-TimeSpan -Seconds 30)
$Restart = New-ScheduledTaskSettingsSet -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable -MultipleInstances IgnoreNew
$Principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
$Task = New-ScheduledTask -Action $Action -Trigger $Trigger -Settings $Restart -Principal $Principal -Description 'Inventory FastAPI LAN server'
Register-ScheduledTask -TaskName $TaskName -InputObject $Task -Force | Out-Null

# One range rule for 8000-8009 (plus a single-port rule when the configured
# port sits outside the range). The legacy per-port rule name is removed.
$fw = Ensure-AppFirewall $Port
if ($fw -eq 'NOADMIN') { Fail 'Administrator rights are required to configure the firewall rule.' }
if ($fw -ne 'OK') { Fail 'Could not configure the Private/Public LocalSubnet firewall rule.' }

if ($NoStart -or $skipStart) {
    if ($skipStart) { Say "The server is already running on port $Port; task and firewall synced, no new instance started." }
    Say "Task synced for port $Port. Clients use http://<Admin-IP>:$Port"
    exit 0
}
Start-ScheduledTask -TaskName $TaskName
Start-Sleep -Seconds 3
$TaskState = (Get-ScheduledTask -TaskName $TaskName).State
Say "Installation complete. Task state: $TaskState"
Say "The server will start automatically at Windows startup."
Say "Admin status: server.bat option 3"
Say "Clients use http://<Admin-IP>:$Port"
exit 0
