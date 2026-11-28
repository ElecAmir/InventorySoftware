#Requires -Version 5.1
# CLI wrapper around port-lib.ps1 for server.bat (batch cannot dot-source).
# Output contract: ASCII KEY=VALUE lines only, one per line.
#   Modes Start/Check/Status print: RESULT / PORT / PID / NAME (+ CONFIG for Status)
#   Mode EnsureFirewall prints: FW
# RESULT is FREE | OWN | FOREIGN | NONE. FW is OK | NOADMIN | FAIL.
param([string]$Mode = 'Start', [int]$Desired = 0)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'port-lib.ps1')
$Root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)

function Write-Result([hashtable]$r, [string]$status) {
    Write-Output ("RESULT=" + $status)
    Write-Output ("PORT=" + $r.Port)
    Write-Output ("PID=" + $r.Pid)
    Write-Output ("NAME=" + $r.Name)
}

switch ($Mode) {
    'Start' {
        $r = Find-AppPort -Root $Root
        Write-Result $r $r.Status
        if ($r.Status -eq 'FREE') { exit 0 }
        if ($r.Status -eq 'OWN') { exit 2 }
        exit 3
    }
    'Check' {
        if ($Desired -le 0) { Write-Output "RESULT=NONE"; Write-Output "PORT=0"; Write-Output "PID=0"; Write-Output "NAME="; exit 3 }
        $r = Find-AppPort -Root $Root -Desired $Desired
        Write-Result $r $r.Status
        if ($r.Status -eq 'FREE') { exit 0 }
        if ($r.Status -eq 'OWN') { exit 2 }
        if ($r.Status -eq 'FOREIGN') { exit 4 }
        exit 3
    }
    'Status' {
        $cfg = Read-ConfiguredPort $Root
        $r = Get-PortStatus -Root $Root -Port $cfg
        Write-Output ("CONFIG=" + $cfg)
        Write-Result $r $r.Status
        exit 0
    }
    'EnsureFirewall' {
        $fw = Ensure-AppFirewall $Desired
        Write-Output ("FW=" + $fw)
        if ($fw -eq 'OK') { exit 0 }
        exit 5
    }
    default {
        Write-Output "RESULT=NONE"
        Write-Output "PORT=0"
        Write-Output "PID=0"
        Write-Output "NAME="
        exit 9
    }
}
