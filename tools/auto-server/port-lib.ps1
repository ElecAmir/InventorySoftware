# Port helpers for the Inventory server.
# Shared by install/status/uninstall scripts and by server.bat (through port-cli.ps1).
# This file defines functions only and has no side effects when dot-sourced.
# ASCII-only contract: callers that parse output (port-cli.ps1) print KEY=VALUE lines.

$PORT_DEFAULT = 8000
$PORT_RANGE_MIN = 8000
$PORT_RANGE_MAX = 8009
$FIREWALL_RULE = 'InventoryServer'
$FIREWALL_RULE_CUSTOM = 'InventoryServer-Custom'
$FIREWALL_RULE_LEGACY = 'InventoryServer8000'

function Get-PortFilePath([string]$Root) {
    return (Join-Path $Root 'app\port.txt')
}

# Single source of truth: app\port.txt, default 8000 when missing/invalid.
function Read-ConfiguredPort([string]$Root) {
    $p = Get-PortFilePath $Root
    try {
        if (Test-Path $p) {
            $raw = [string](Get-Content -Path $p -Raw -ErrorAction SilentlyContinue)
            if ($raw -ne $null) {
                $raw = $raw.Trim()
                $n = 0
                if ([int]::TryParse($raw, [ref]$n) -and $n -ge 1 -and $n -le 65535) {
                    return $n
                }
            }
        }
    } catch {}
    return $PORT_DEFAULT
}

function Write-ConfiguredPort([string]$Root, [int]$Port) {
    Set-Content -Path (Get-PortFilePath $Root) -Value "$Port" -Encoding ASCII -ErrorAction Stop
}

# A manually entered port must be numeric and outside the privileged range.
function Test-ManualPortValid([int]$Port) {
    return ($Port -ge 1024 -and $Port -le 65535)
}

function Get-PortListener([int]$Port) {
    Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
        Select-Object -First 1
}

function Get-ListenerOwner([object]$Conn) {
    $info = @{ Pid = 0; Name = ''; CommandLine = '' }
    if ($null -eq $Conn) { return $info }
    $pidNum = [int]$Conn.OwningProcess
    $info.Pid = $pidNum
    try {
        $pr = Get-Process -Id $pidNum -ErrorAction SilentlyContinue
        if ($pr) { $info.Name = [string]$pr.ProcessName }
    } catch {}
    try {
        $w = Get-CimInstance Win32_Process -Filter "ProcessId = $pidNum" -ErrorAction SilentlyContinue
        if ($w -and $w.CommandLine) { $info.CommandLine = [string]$w.CommandLine }
    } catch {}
    return $info
}

# "Ours" = a uvicorn main:app process running from this project's folder.
# This is the same fingerprint server.bat :STOP uses to kill stale instances.
function Test-IsOwnServerCommand([string]$CommandLine, [string]$Root) {
    if ([string]::IsNullOrEmpty($CommandLine)) { return $false }
    $pat = [regex]::Escape($Root.TrimEnd('\'))
    return (($CommandLine -match '(?i)(uvicorn\s+main:app|run_server\.py)') -and ($CommandLine -match $pat))
}

function Get-PortStatus([string]$Root, [int]$Port) {
    $listener = Get-PortListener $Port
    if ($null -eq $listener) {
        return @{ Status = 'FREE'; Port = $Port; Pid = 0; Name = '' }
    }
    $owner = Get-ListenerOwner $listener
    if (Test-IsOwnServerCommand $owner.CommandLine $Root) {
        return @{ Status = 'OWN'; Port = $Port; Pid = $owner.Pid; Name = $owner.Name }
    }
    return @{ Status = 'FOREIGN'; Port = $Port; Pid = $owner.Pid; Name = $owner.Name }
}

# Resolution order: configured port first (default 8000), then 8000-8009 in order.
# An OWN hit stops the search immediately: starting another instance next to our
# own server must never happen (two writers on one SQLite file). Returns a
# hashtable @{ Status; Port; Pid; Name } with Status FREE|OWN|FOREIGN|NONE.
# With -Desired, only that single port is checked (manual entry).
function Find-AppPort([string]$Root, [int]$Desired = 0) {
    $candidates = @()
    if ($Desired -gt 0) {
        $candidates += $Desired
    } else {
        $configured = Read-ConfiguredPort $Root
        $candidates += $configured
        for ($p = $PORT_RANGE_MIN; $p -le $PORT_RANGE_MAX; $p++) {
            if ($p -ne $configured) { $candidates += $p }
        }
    }
    foreach ($c in $candidates) {
        if ($c -lt 1 -or $c -gt 65535) { continue }
        $st = Get-PortStatus $Root $c
        if ($st.Status -eq 'FREE') { return $st }
        if ($st.Status -eq 'OWN') { return $st }
        if ($Desired -gt 0) { return $st }
    }
    if ($Desired -gt 0) {
        return @{ Status = 'NONE'; Port = $Desired; Pid = 0; Name = '' }
    }
    return @{ Status = 'NONE'; Port = 0; Pid = 0; Name = '' }
}

function Test-IsAdmin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    $p = New-Object Security.Principal.WindowsPrincipal($id)
    return $p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

# One range rule (8000-8009) plus, only when the configured port sits outside
# the range, a second single-port rule. Removes the legacy per-port rule name.
# Returns OK | NOADMIN | FAIL. Never throws.
function Ensure-AppFirewall([int]$Port) {
    if (-not (Test-IsAdmin)) { return 'NOADMIN' }
    & netsh.exe advfirewall firewall delete rule name=$FIREWALL_RULE_LEGACY | Out-Null
    & netsh.exe advfirewall firewall delete rule name=$FIREWALL_RULE | Out-Null
    & netsh.exe advfirewall firewall delete rule name=$FIREWALL_RULE_CUSTOM | Out-Null
    $rangeSpec = "$PORT_RANGE_MIN-$PORT_RANGE_MAX"
    & netsh.exe advfirewall firewall add rule name=$FIREWALL_RULE dir=in action=allow protocol=TCP localport=$rangeSpec profile=private,public remoteip=localsubnet | Out-Null
    if ($LASTEXITCODE -ne 0) { return 'FAIL' }
    if ($Port -lt $PORT_RANGE_MIN -or $Port -gt $PORT_RANGE_MAX) {
        & netsh.exe advfirewall firewall add rule name=$FIREWALL_RULE_CUSTOM dir=in action=allow protocol=TCP localport=$Port profile=private,public remoteip=localsubnet | Out-Null
        if ($LASTEXITCODE -ne 0) { return 'FAIL' }
    }
    return 'OK'
}
