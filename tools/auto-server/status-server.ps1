#Requires -Version 5.1
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent (Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path))
$TaskName = 'InventoryServer'
. (Join-Path $PSScriptRoot 'port-lib.ps1')
$Port = Read-ConfiguredPort $Root
$errBefore = $Error.Count
$Task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
$queryError = if ($Error.Count -gt $errBefore) { $Error[0] } else { $null }
if (-not $Task) {
    $category = if ($queryError) { [string]$queryError.CategoryInfo.Category } else { '' }
    if ($queryError -and $category -notmatch 'NotFound|ObjectNotFound') {
        # The query itself failed (permissions, corrupt task XML, ...).
        # Never misreport that as "not installed". Category is matched
        # instead of the message text so it works on any Windows language.
        Write-Host "[Inventory] Cannot inspect the scheduled task: $($queryError.Exception.Message)" -ForegroundColor Yellow
        Write-Host '[Inventory] Tip: right-click server.bat, choose Run as administrator, then try option 3 again.' -ForegroundColor Yellow
        exit 2
    }
    # Get-ScheduledTask silently skips tasks this user may not read, so a
    # "not found" from the module alone is not conclusive. schtasks.exe
    # distinguishes the two cases: "Access is denied" means the task
    # EXISTS but needs elevation to inspect; "cannot find the file"
    # means it is genuinely absent.
    # (Preference is relaxed for this call only: schtasks reports via
    # stderr, which would otherwise terminate the script.)
    $sch = & { $ErrorActionPreference = 'Continue'; schtasks.exe /Query /TN $TaskName 2>&1 } | Out-String
    if ($sch -match 'denied') {
        Write-Host '[Inventory] The scheduled task exists, but this console may not read it.' -ForegroundColor Yellow
        Write-Host '[Inventory] Right-click server.bat, choose Run as administrator, then try option 3 again.' -ForegroundColor Yellow
        exit 2
    }
    if ($sch -notmatch 'cannot find') {
        Write-Host "[Inventory] Unexpected task query result: $sch" -ForegroundColor Yellow
        exit 2
    }
    Write-Host '[Inventory] Automatic server task is not installed.' -ForegroundColor Yellow
    $rule = (& netsh.exe advfirewall firewall show rule name='InventoryServer' 2>$null) | Select-String 'Rule Name' | Select-Object -First 1
    $legacy = (& netsh.exe advfirewall firewall show rule name='InventoryServer8000' 2>$null) | Select-String 'Rule Name' | Select-Object -First 1
    if ($legacy) {
        Write-Host '[Inventory] Note: the legacy firewall rule InventoryServer8000 from a previous install still exists.' -ForegroundColor Yellow
    }
    if ($rule) {
        Write-Host '[Inventory] Note: the firewall rule InventoryServer from a previous install still exists.' -ForegroundColor Yellow
    }
    Write-Host '[Inventory] Install it with server.bat option 1.' -ForegroundColor Yellow
    exit 1
}
# The task exists: verify it still points at this installation.
# (A task installed before the app/ reorganization points elsewhere and
# its server fails to start.)
$AppDir = Join-Path $Root 'app'
if (@($Task.Actions | Where-Object { $_.WorkingDirectory -eq $AppDir }).Count -eq 0) {
    Write-Host "[Inventory] WARNING: the task does not point at $AppDir." -ForegroundColor Yellow
    Write-Host '[Inventory] It may belong to an older layout. Reinstall with server.bat option 5, then option 1.' -ForegroundColor Yellow
}
$Info = Get-ScheduledTaskInfo -TaskName $TaskName
Write-Host "[Inventory] Task state: $($Task.State)"
Write-Host "[Inventory] Last run: $($Info.LastRunTime)  Exit code: $($Info.LastTaskResult)"
$IPs = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | Where-Object {$_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*'} | Select-Object -ExpandProperty IPAddress
foreach($ip in $IPs) { Write-Host "[Inventory] Client address: http://$ip`:$Port" }
try {
    $r = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/api/state" -UseBasicParsing -TimeoutSec 3
    Write-Host "[Inventory] Local HTTP check: $($r.StatusCode) (server reachable)"
} catch {
    # An anonymous /api/state probe gets 401 when the server is healthy (auth
    # required), so only a missing/refused connection means down-or-starting.
    $code = 0
    try { $resp = $_.Exception.Response; if ($resp) { $code = [int]$resp.StatusCode } } catch {}
    if ($code -eq 401) {
        Write-Host "[Inventory] Local HTTP check: 401 (server reachable, login required)"
    } else {
        Write-Host "[Inventory] Local HTTP check: failed (server may still be starting or is stopped)"
    }
}
Write-Host "[Inventory] Log folder: $($Root)\logs"
