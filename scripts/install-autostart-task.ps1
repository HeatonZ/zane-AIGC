#requires -Version 5.1
<#
.SYNOPSIS
Registers a logon-only Windows scheduled task for Zane AIGC Workbench (no watchdog, no polling).
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string] $ConfigFile,

    [string] $TaskName = 'Zane AIGC Workbench Autostart',

    [int] $DelaySeconds = 30
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$repoRoot = Split-Path -Parent $PSScriptRoot
$vbsPath = Join-Path $PSScriptRoot 'start-hidden.vbs'
$resolvedConfig = [System.IO.Path]::GetFullPath($ConfigFile)

if (-not (Test-Path -LiteralPath $vbsPath -PathType Leaf)) {
    throw "Launcher script not found: $vbsPath"
}
if (-not (Test-Path -LiteralPath $resolvedConfig -PathType Leaf)) {
    throw "Config file not found: $resolvedConfig"
}
$repoRootPrefix = $repoRoot.TrimEnd([char[]] @('\', '/')) + [System.IO.Path]::DirectorySeparatorChar
if ($resolvedConfig.Equals($repoRoot, [System.StringComparison]::OrdinalIgnoreCase) -or
    $resolvedConfig.StartsWith($repoRootPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "ConfigFile must reside outside source root: $repoRoot"
}

$existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($null -ne $existing) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
}

$action = New-ScheduledTaskAction `
    -Execute 'wscript.exe' `
    -Argument "//nologo `"$vbsPath`" `"$resolvedConfig`"" `
    -WorkingDirectory $repoRoot

$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
if ($DelaySeconds -gt 0) {
    $trigger.Delay = "PT${DelaySeconds}S"
}

$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -MultipleInstances IgnoreNew

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Description 'Start Zane AIGC Workbench once at user logon (no watchdog).' | Out-Null

Write-Output "Registered logon-only task '$TaskName' -> $vbsPath `"$resolvedConfig`""
