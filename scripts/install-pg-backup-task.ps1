#requires -Version 5.1
[CmdletBinding()]
param(
    [string] $TaskName = 'Zane Postgres Auto Backup',
    [string] $ConfigFile = '',
    [string] $Python = '',
    [string] $BackupDir = '',
    [string] $PgDump = '',
    [string] $Time = '04:00',
    [int] $EveryHours = 0,
    [int] $KeepCount = 14,
    [int] $KeepDays = 14,
    [switch] $RunNow,
    [switch] $Uninstall
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Get-NormalizedPath {
    param([string] $Value)
    return ([System.IO.Path]::GetFullPath($Value)).TrimEnd([char[]] @('\', '/'))
}

if ($Uninstall) {
    $existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($null -eq $existing) {
        Write-Host "[pg-backup-task] Scheduled task '$TaskName' does not exist."
        exit 0
    }
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "[pg-backup-task] Removed scheduled task '$TaskName'."
    exit 0
}

if ([string]::IsNullOrWhiteSpace($ConfigFile)) {
    throw 'ConfigFile is required unless -Uninstall is specified.'
}

$scriptRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$repoRoot = Get-NormalizedPath (Join-Path $scriptRoot '..')
$backupScript = Join-Path $scriptRoot 'backup_pg.py'
if (-not (Test-Path -LiteralPath $backupScript -PathType Leaf)) {
    throw "Backup script not found: $backupScript"
}

$resolvedConfig = Get-NormalizedPath $ConfigFile
if ($resolvedConfig -eq $repoRoot -or $resolvedConfig.StartsWith($repoRoot + [System.IO.Path]::DirectorySeparatorChar, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "ConfigFile must reside outside the repository root: $resolvedConfig"
}
if (-not (Test-Path -LiteralPath $resolvedConfig -PathType Leaf)) {
    throw "ConfigFile not found: $resolvedConfig"
}

$parsedConfig = Get-Content -LiteralPath $resolvedConfig -Raw -Encoding UTF8 | ConvertFrom-Json
if ([string]::IsNullOrWhiteSpace($Python)) {
    if ($null -ne $parsedConfig.PSObject.Properties['python'] -and -not [string]::IsNullOrWhiteSpace([string] $parsedConfig.python)) {
        $Python = [string] $parsedConfig.python
    }
    elseif (-not [string]::IsNullOrWhiteSpace($env:ZANE_PYTHON)) {
        $Python = $env:ZANE_PYTHON
    }
    else {
        $cmd = Get-Command python.exe -ErrorAction SilentlyContinue
        if ($null -eq $cmd) { $cmd = Get-Command python -ErrorAction SilentlyContinue }
        if ($null -ne $cmd) { $Python = $cmd.Source }
    }
}
if ([string]::IsNullOrWhiteSpace($Python) -or -not (Test-Path -LiteralPath $Python -PathType Leaf)) {
    throw 'Python executable not found; pass -Python or set python in ConfigFile.'
}
$resolvedPython = Get-NormalizedPath $Python

$argList = @(
    '-B',
    "`"$backupScript`"",
    '--config-file',
    "`"$resolvedConfig`"",
    '--label',
    'auto',
    '--keep-count',
    [string] $KeepCount,
    '--keep-days',
    [string] $KeepDays
)
if (-not [string]::IsNullOrWhiteSpace($BackupDir)) {
    $resolvedBackupDir = Get-NormalizedPath $BackupDir
    if ($resolvedBackupDir -eq $repoRoot -or $resolvedBackupDir.StartsWith($repoRoot + [System.IO.Path]::DirectorySeparatorChar, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "BackupDir must reside outside the repository root: $resolvedBackupDir"
    }
    $argList += @('--backup-dir', "`"$resolvedBackupDir`"")
}
if (-not [string]::IsNullOrWhiteSpace($PgDump)) {
    $argList += @('--pg-dump', "`"$(Get-NormalizedPath $PgDump)`"")
}

$action = New-ScheduledTaskAction -Execute $resolvedPython -Argument ($argList -join ' ') -WorkingDirectory $repoRoot
$at = [datetime]::ParseExact($Time, 'HH:mm', [System.Globalization.CultureInfo]::InvariantCulture)
$trigger = New-ScheduledTaskTrigger -Daily -At $at
if ($EveryHours -gt 0) {
    $repetition = New-ScheduledTaskTrigger -Once -At $at -RepetitionInterval (New-TimeSpan -Hours $EveryHours)
    $trigger.Repetition = $repetition.Repetition
}

$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Hours 2) `
    -MultipleInstances IgnoreNew

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Write-Host "[pg-backup-task] Registered '$TaskName' (daily at $Time$(if ($EveryHours -gt 0) { ", every ${EveryHours}h" }), keepCount=$KeepCount, keepDays=$KeepDays)."

if ($RunNow) {
    Start-ScheduledTask -TaskName $TaskName
    Write-Host "[pg-backup-task] Triggered immediate run for '$TaskName'."
}
