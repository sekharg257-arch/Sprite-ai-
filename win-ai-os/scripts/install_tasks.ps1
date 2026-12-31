#Requires -Version 5.1
<#
.SYNOPSIS
    Validates and optionally registers WinAI-OS Scheduled Tasks (dry-run by default).
.DESCRIPTION
    Prepares two least-privilege tasks:
      - WinAI-OS Daemon Startup (headless Session 0 supervision plane)
      - WinAI-OS Worker Logon   (interactive Session 1+ desktop/DPAPI worker)
    Does NOT execute registration unless -Apply is explicitly supplied.
    Never stores plaintext credentials in XML or script parameters.
#>
[CmdletBinding()]
param(
    [switch]$Apply,
    [string]$ProjectRoot = ""
)

$ErrorActionPreference = "Stop"

$ScriptDir = if ($PSScriptRoot) { $PSScriptRoot } else { Split-Path -Parent $MyInvocation.MyCommand.Path }
if (-not $ProjectRoot) {
    $ProjectRoot = Split-Path -Parent $ScriptDir
}
$DaemonXml = Join-Path $ScriptDir "daemon_startup.xml"
$WorkerXml = Join-Path $ScriptDir "worker_logon.xml"

foreach ($XmlPath in @($DaemonXml, $WorkerXml)) {
    if (-not (Test-Path -LiteralPath $XmlPath -PathType Leaf)) {
        throw "Missing task XML template: $XmlPath"
    }
    [xml]$null = Get-Content -LiteralPath $XmlPath -Raw -Encoding UTF8
}

$Tasks = @(
    @{ Name = "WinAI-OS\DaemonStartup"; Xml = $DaemonXml; Note = "Session 0 headless least-privilege account (prefer NT SERVICE\WinAIDaemon over SYSTEM)." },
    @{ Name = "WinAI-OS\WorkerLogon";   Xml = $WorkerXml; Note = "Session 1+ interactive owner logon (required for user DPAPI and desktop tiers)." }
)

Write-Host "WinAI-OS Task Registration Plan (ProjectRoot=$ProjectRoot)"
foreach ($Task in $Tasks) {
    Write-Host "  Task: $($Task.Name)"
    Write-Host "  XML : $($Task.Xml)"
    Write-Host "  Note: $($Task.Note)"
    if ($Apply) {
        $ArgList = @("/Create", "/TN", $Task.Name, "/XML", $Task.Xml, "/F")
        Write-Host "  Executing: schtasks.exe $($ArgList -join ' ')"
        & schtasks.exe @ArgList
        if ($LASTEXITCODE -ne 0) {
            throw "schtasks.exe failed for $($Task.Name) with exit code $LASTEXITCODE"
        }
    } else {
        Write-Host "  [DRY-RUN] schtasks.exe /Create /TN `"$($Task.Name)`" /XML `"$($Task.Xml)`" /F"
    }
}

if (-not $Apply) {
    Write-Host "Dry-run complete. Re-run with -Apply in an elevated prompt to register tasks."
}
