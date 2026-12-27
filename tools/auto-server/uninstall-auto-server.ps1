#Requires -Version 5.1
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$TaskName = 'InventoryServer'
$LegacyTaskName = 'InventoryDemoServer'
$AllTaskNames = @($TaskName, $LegacyTaskName)
$Root = Split-Path -Parent (Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path))
. (Join-Path $PSScriptRoot 'port-lib.ps1')
$Port = Read-ConfiguredPort $Root
$stopped = @()

function Stop-InventoryProcess([System.Diagnostics.Process]$Process, [string]$Source) {
    if ($null -eq $Process -or $Process.HasExited) { return }
    Write-Host "[Inventory] Stopping $Source process PID $($Process.Id)..."
    try { $Process.CloseMainWindow() | Out-Null } catch {}
    if (-not $Process.WaitForExit(5000)) {
        Write-Host "[Inventory] Process did not stop gracefully; forcing PID $($Process.Id)."
        try { $Process.Kill() } catch {}
        $Process.WaitForExit(5000)
    }
    if ($Process.HasExited) { $script:stopped += $Process.Id }
}

# Stop the scheduled task first. Deleting a task alone does not stop its current process.
foreach ($n in $AllTaskNames) {
    $task = Get-ScheduledTask -TaskName $n -ErrorAction SilentlyContinue
    if ($task) {
        Stop-ScheduledTask -TaskName $n -ErrorAction SilentlyContinue
        Start-Sleep -Milliseconds 500
    }
}

# Capture command lines before removing the task. Match this project's Python and main.py only.
$rootPattern = [regex]::Escape($Root.TrimEnd('\'))
$processes = Get-CimInstance Win32_Process -Filter "Name = 'python.exe' OR Name = 'pythonw.exe'" |
    Where-Object {
        $_.CommandLine -and
        $_.CommandLine -match '(?i)(uvicorn\s+main:app|run_server\.py)' -and
        $_.CommandLine -match '(?i)' + $rootPattern
    }
foreach ($item in $processes) {
    $p = Get-Process -Id ([int]$item.ProcessId) -ErrorAction SilentlyContinue
    if ($p) { Stop-InventoryProcess $p 'Inventory' }
}

# Remove only this application's scheduled task and firewall rules
# (including the legacy per-port rule name from older installs).
foreach ($n in $AllTaskNames) {
    Unregister-ScheduledTask -TaskName $n -Confirm:$false -ErrorAction SilentlyContinue
}
& netsh.exe advfirewall firewall delete rule name='InventoryServer' | Out-Null
& netsh.exe advfirewall firewall delete rule name='InventoryServer-Custom' | Out-Null
& netsh.exe advfirewall firewall delete rule name='InventoryServer8000' | Out-Null

# Verify the application did not leave a listener on its configured port.
$listener = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($listener) {
    Write-Host "[Inventory] WARNING: port $Port is still in use by another process; it was not terminated." -ForegroundColor Yellow
    foreach ($l in $listener) { Write-Host "[Inventory] Remaining PID: $($l.OwningProcess)" }
} else {
    Write-Host "[Inventory] Port $Port is free. Inventory server stopped."
}
Write-Host "[Inventory] Scheduled task and named firewall rule removed."
Write-Host "[Inventory] Database and project files were not deleted."
