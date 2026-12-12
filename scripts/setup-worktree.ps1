#requires -Version 5.1
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string] $Path,

    [Parameter(Mandatory = $true)]
    [string] $Branch,

    [string] $Base = 'origin/main',

    [switch] $NoFetch,

    [switch] $BootstrapBunTypes
)

Set-StrictMode -Version Latest

function Write-Step {
    param([string] $Message)
    Write-Host "[setup-worktree] $Message"
}

function Stop-WithError {
    param([string] $Message)
    Write-Error "[setup-worktree] $Message"
    exit 1
}

function Get-NormalizedPath {
    param([string] $Value)
    if ([string]::IsNullOrWhiteSpace($Value)) { return $Value }
    return ([System.IO.Path]::GetFullPath($Value)).TrimEnd([char[]] @('\', '/'))
}

function Invoke-GitCapture {
    param(
        [string[]] $Arguments,
        [string] $WorkingDirectory
    )
    $oldPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = & git -C $WorkingDirectory @Arguments 2>&1
        $code = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $oldPreference
    }
    if ($code -ne 0) {
        $text = ($output | Out-String).Trim()
        Stop-WithError "git $($Arguments -join ' ') failed in ${WorkingDirectory}: $text"
    }
    return $output
}

function Test-GitRef {
    param(
        [string] $Ref,
        [string] $WorkingDirectory
    )
    $oldPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        & git -C $WorkingDirectory show-ref --verify --quiet $Ref 2>&1 | Out-Null
        return ($LASTEXITCODE -eq 0)
    }
    finally {
        $ErrorActionPreference = $oldPreference
    }
}

function Get-WorktreeEntries {
    param([string] $WorkingDirectory)
    $lines = @(Invoke-GitCapture -Arguments @('worktree', 'list', '--porcelain') -WorkingDirectory $WorkingDirectory)
    $entries = @()
    $current = $null
    foreach ($line in $lines) {
        $text = [string] $line
        if ([string]::IsNullOrWhiteSpace($text)) {
            if ($null -ne $current) { $entries += $current; $current = $null }
            continue
        }
        $separator = $text.IndexOf(' ')
        if ($separator -lt 0) { continue }
        $key = $text.Substring(0, $separator)
        $value = $text.Substring($separator + 1)
        if ($key -eq 'worktree') {
            if ($null -ne $current) { $entries += $current }
            $current = @{ worktree = $value }
        }
        elseif ($null -ne $current) {
            $current[$key] = $value
        }
    }
    if ($null -ne $current) { $entries += $current }
    return $entries
}

if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    Stop-WithError 'git not found on PATH.'
}
if (-not ([System.Runtime.InteropServices.RuntimeInformation]::IsOSPlatform([System.Runtime.InteropServices.OSPlatform]::Windows))) {
    Stop-WithError 'Windows junctions are required; this script only supports Windows.'
}

$scriptRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$repoRoot = Get-NormalizedPath (Join-Path $scriptRoot '..')
$insideWorkTree = (Invoke-GitCapture -Arguments @('rev-parse', '--is-inside-work-tree') -WorkingDirectory $repoRoot | Select-Object -First 1)
if ([string] $insideWorkTree -ne 'true') {
    Stop-WithError "Not inside a Git working tree: $repoRoot"
}

$worktreePath = Get-NormalizedPath $(if ([System.IO.Path]::IsPathRooted($Path)) { $Path } else { Join-Path $repoRoot $Path })
if ($worktreePath -ieq $repoRoot) {
    Stop-WithError 'Path must be a separate directory, not the repository root.'
}

$commonDir = (Invoke-GitCapture -Arguments @('rev-parse', '--path-format=absolute', '--git-common-dir') -WorkingDirectory $repoRoot | Select-Object -First 1)
$mainWorktree = Get-NormalizedPath (Split-Path -Parent $commonDir)
if (-not (Test-Path -LiteralPath (Join-Path $mainWorktree '.git'))) {
    Stop-WithError "Cannot resolve the main worktree from git common dir: $commonDir"
}

$sourceModules = Join-Path $mainWorktree 'node_modules'
if (-not (Test-Path -LiteralPath $sourceModules -PathType Container)) {
    Stop-WithError "Source node_modules is missing: $sourceModules. Run the repository dependency install in the main worktree first."
}
foreach ($marker in @('typescript/package.json', '.bin/tsx')) {
    if (-not (Test-Path -LiteralPath (Join-Path $sourceModules $marker) -PathType Leaf)) {
        Stop-WithError "Dependency marker is missing in ${sourceModules}: $marker. Run the repository dependency install in the main worktree first."
    }
}

if (-not $NoFetch) {
    Write-Step 'Fetching origin/main...'
    Invoke-GitCapture -Arguments @('fetch', 'origin', 'main', '--prune') -WorkingDirectory $repoRoot | Out-Null
}
Invoke-GitCapture -Arguments @('rev-parse', '--verify', '--quiet', "$Base`^{commit}") -WorkingDirectory $repoRoot | Out-Null

$expectedBranchRef = "refs/heads/$Branch"
$entries = @(Get-WorktreeEntries -WorkingDirectory $repoRoot)
$existingEntry = $entries | Where-Object { (Get-NormalizedPath $_['worktree']) -ieq $worktreePath } | Select-Object -First 1
if ($null -ne $existingEntry) {
    if ($existingEntry.ContainsKey('detached') -or -not $existingEntry.ContainsKey('branch') -or $existingEntry['branch'] -ine $expectedBranchRef) {
        Stop-WithError "Worktree already registered at $worktreePath with a different branch/state: $($existingEntry | Out-String)"
    }
    Write-Step "Worktree already registered at $worktreePath on $Branch."
}
else {
    if (Test-Path -LiteralPath $worktreePath) {
        Stop-WithError "Path exists but is not a registered worktree: $worktreePath. Choose another path or remove it explicitly."
    }
    $parent = Split-Path -Parent $worktreePath
    if (-not (Test-Path -LiteralPath $parent -PathType Container)) {
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }
    if (Test-GitRef -Ref $expectedBranchRef -WorkingDirectory $repoRoot) {
        Write-Step "Adding worktree at $worktreePath using existing branch $Branch."
        Invoke-GitCapture -Arguments @('worktree', 'add', $worktreePath, $Branch) -WorkingDirectory $repoRoot | Out-Null
    }
    else {
        Write-Step "Creating branch $Branch from $Base and worktree at $worktreePath."
        Invoke-GitCapture -Arguments @('worktree', 'add', '-b', $Branch, $worktreePath, $Base) -WorkingDirectory $repoRoot | Out-Null
    }
}

$targetModules = Join-Path $worktreePath 'node_modules'
$junctionReady = $false
$existingModules = Get-Item -LiteralPath $targetModules -Force -ErrorAction SilentlyContinue
if ($null -ne $existingModules) {
    $isJunction = (($existingModules.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) -and ($existingModules.LinkType -eq 'Junction')
    if (-not $isJunction) {
        Stop-WithError "node_modules already exists at $targetModules but is not a junction. Move or remove it explicitly before rerunning."
    }
    $actualTargets = @($existingModules.Target)
    if ($actualTargets.Count -ne 1) {
        Stop-WithError "node_modules junction at $targetModules has an unexpected target list: $($actualTargets -join ', '). Remove it explicitly before rerunning."
    }
    $actualModules = Get-NormalizedPath $actualTargets[0]
    $expectedModules = Get-NormalizedPath $sourceModules
    if ($actualModules -ine $expectedModules) {
        Stop-WithError "node_modules junction at $targetModules points to $actualModules, expected $expectedModules. Remove the wrong junction explicitly before rerunning."
    }
    if (-not (Test-Path -LiteralPath $actualModules -PathType Container)) {
        Stop-WithError "node_modules junction target is missing: $actualModules. Fix the shared node_modules or remove the junction explicitly before rerunning."
    }
    Write-Step "node_modules junction already exists and points to $actualModules; reusing it."
    $junctionReady = $true
}

$bunTypesManifest = Join-Path $sourceModules 'bun-types/package.json'
if (-not (Test-Path -LiteralPath $bunTypesManifest -PathType Leaf)) {
    if (-not $BootstrapBunTypes) {
        Stop-WithError "bun-types is missing from $sourceModules. Install it once in the main worktree (npm install --no-save --no-package-lock --ignore-scripts bun-types), or rerun this script with -BootstrapBunTypes."
    }
    if (-not (Get-Command npm -ErrorAction SilentlyContinue)) {
        Stop-WithError 'npm not found on PATH; cannot bootstrap bun-types. Install it in the main worktree first.'
    }
    Write-Step 'bun-types is missing; installing into the shared node_modules (this may reconcile the dependency tree; tracked files are not changed)...'
    $oldPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        & npm --prefix $mainWorktree install --no-save --no-package-lock --ignore-scripts bun-types 2>&1 | ForEach-Object { Write-Host "[npm] $_" }
        $code = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $oldPreference
    }
    if ($code -ne 0) {
        Stop-WithError "npm install bun-types failed with exit code $code."
    }
    if (-not (Test-Path -LiteralPath $bunTypesManifest -PathType Leaf)) {
        Stop-WithError "bun-types still missing after install: $bunTypesManifest"
    }
}
else {
    Write-Step 'bun-types is present in the shared node_modules.'
}

if (-not $junctionReady) {
    Write-Step "Creating node_modules junction: $targetModules -> $sourceModules"
    New-Item -ItemType Junction -Path $targetModules -Target $sourceModules | Out-Null

    $created = Get-Item -LiteralPath $targetModules -Force -ErrorAction SilentlyContinue
    if ($null -eq $created -or $created.LinkType -ne 'Junction' -or (($created.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -eq 0)) {
        Stop-WithError "Failed to verify the node_modules junction at $targetModules."
    }
    $expectedSource = Get-NormalizedPath $sourceModules
    $actualSources = @($created.Target) | ForEach-Object { Get-NormalizedPath $_ }
    if (-not ($actualSources -contains $expectedSource)) {
        Stop-WithError "Junction target mismatch at $targetModules. Expected $expectedSource, got $($actualSources -join ', ')."
    }
}
foreach ($marker in @('typescript/package.json', '.bin/tsx')) {
    if (-not (Test-Path -LiteralPath (Join-Path $targetModules $marker) -PathType Leaf)) {
        Stop-WithError "Junction was created but dependencies are not visible through it: $(Join-Path $targetModules $marker)"
    }
}

Write-Step "Done. Worktree: $worktreePath (branch: $Branch)"
