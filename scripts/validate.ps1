[CmdletBinding()]
param(
    [switch]$SkipGlobalCheck,
    [switch]$Help
)

if ($Help) {
    Write-Host "validate.ps1 - validate repository encodings, portability, scripts, hooks, and wiring"
    Write-Host "  .\scripts\validate.ps1                  Run all checks (including global sync)"
    Write-Host "  .\scripts\validate.ps1 -SkipGlobalCheck Repository-local checks only"
    Write-Host "  .\scripts\validate.ps1 -Help            Show this help"
    Write-Host "Exit codes: 0 = all passed, 1 = one or more checks failed"
    exit 0
}

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
. (Join-Path $RepoRoot 'dotagents\scripts\_common.ps1')

$script:PassCount = 0
$script:FailCount = 0

function Assert-True {
    param([bool]$Condition, [string]$Message)
    if ($Condition) {
        Write-Host ("[PASS] " + $Message)
        $script:PassCount = $script:PassCount + 1
    } else {
        Write-Host ("[FAIL] " + $Message)
        $script:FailCount = $script:FailCount + 1
    }
}

function Get-RelativePath {
    param([string]$Path)
    return ($Path.Substring($RepoRoot.Length).TrimStart('\', '/') -replace '\\', '/')
}

function Find-PosixBash {
    $candidates = @()
    $gitCmd = Get-Command git -ErrorAction SilentlyContinue
    if ($null -ne $gitCmd) {
        $gitRoot = Split-Path -Parent (Split-Path -Parent $gitCmd.Source)
        $candidates += (Join-Path $gitRoot 'bin\bash.exe')
        $candidates += (Join-Path $gitRoot 'usr\bin\bash.exe')
    }
    $candidates += 'C:\Program Files\Git\bin\bash.exe'
    foreach ($cand in $candidates) {
        if (-not [string]::IsNullOrWhiteSpace($cand) -and (Test-Path -LiteralPath $cand -PathType Leaf)) {
            return $cand
        }
    }
    $pathBash = Get-Command bash -ErrorAction SilentlyContinue
    if ($null -ne $pathBash -and ($pathBash.Source -notmatch '[\\/]Windows[\\/]system32[\\/]bash\.exe$')) {
        return $pathBash.Source
    }
    return $null
}

$repoFiles = @(Get-ChildItem -LiteralPath $RepoRoot -Recurse -File -Force | Where-Object {
    ($_.FullName -notmatch '[\\/]\.git([\\/]|$)') -and
    ($_.Name -notmatch '\.bak($|\.)') -and
    ($_.FullName -ne (Join-Path $RepoRoot '.dotfiles-state.json'))
})

# --- 1. PowerShell scripts ---
Write-Host "`n== Root PowerShell scripts =="
$ps1Files = @($repoFiles | Where-Object { $_.Extension -eq '.ps1' } | Sort-Object FullName)
Assert-True ($ps1Files.Count -gt 0) ("Found {0} PowerShell scripts" -f $ps1Files.Count)
foreach ($f in $ps1Files) {
    $rel = Get-RelativePath -Path $f.FullName
    Assert-True (Test-HasBom -Path $f.FullName) ("{0}: UTF-8 with BOM" -f $rel)
    $tokens = $null
    $parseErrors = $null
    $null = [System.Management.Automation.Language.Parser]::ParseFile($f.FullName, [ref]$tokens, [ref]$parseErrors)
    $errCount = @($parseErrors).Count
    $msg = "{0}: parses without errors" -f $rel
    if ($errCount -gt 0) { $msg += " (" + $parseErrors[0].Message + ")" }
    Assert-True ($errCount -eq 0) $msg
}

# --- 2. Shell scripts and Git hooks ---
Write-Host "`n== Shell scripts & Git hooks =="
$hooksDir = (Get-NormalizedPath -Path (Join-Path $RepoRoot '.githooks'))
$rootSetupPath = (Get-NormalizedPath -Path (Join-Path $RepoRoot 'setup'))
$shellFiles = @($repoFiles | Where-Object {
    ((Get-NormalizedPath -Path $_.FullName) -eq $rootSetupPath) -or
    ($_.Extension -eq '.sh') -or
    ((Get-NormalizedPath -Path $_.DirectoryName) -eq $hooksDir)
} | Sort-Object FullName)
Assert-True ($shellFiles.Count -gt 0) ("Found {0} shell/hook files" -f $shellFiles.Count)
$bashExe = Find-PosixBash
foreach ($f in $shellFiles) {
    $rel = Get-RelativePath -Path $f.FullName
    Assert-True (-not (Test-HasBom -Path $f.FullName)) ("{0}: UTF-8 without BOM" -f $rel)
    $rawBytes = [System.IO.File]::ReadAllBytes($f.FullName)
    $hasCr = ($rawBytes -contains 0x0D)
    Assert-True (-not $hasCr) ("{0}: LF line endings (no CR)" -f $rel)
    if ($null -ne $bashExe) {
        & $bashExe -n $rel
        Assert-True ($LASTEXITCODE -eq 0) ("{0}: passes bash -n" -f $rel)
    }
}
if ($null -eq $bashExe) {
    Write-Host "[SKIP] bash -n syntax check skipped (no non-WSL bash binary found)"
}

# --- 3. UTF-8 without BOM for text/config/code files ---
Write-Host "`n== UTF-8 without BOM =="
$noBomExts = @('.md', '.json', '.jsonc', '.mjs', '.lua')
$noBomNames = @('.gitignore', '.gitattributes', 'setup.cmd')
$noBomFiles = @($repoFiles | Where-Object {
    ($noBomExts -contains $_.Extension) -or ($noBomNames -contains $_.Name)
} | Sort-Object FullName)
Assert-True ($noBomFiles.Count -gt 0) ("Checking {0} text/config/code files for no BOM" -f $noBomFiles.Count)
foreach ($f in $noBomFiles) {
    $rel = Get-RelativePath -Path $f.FullName
    Assert-True (-not (Test-HasBom -Path $f.FullName)) ("{0}: UTF-8 without BOM" -f $rel)
}

# --- 4. Portability ---
Write-Host "`n== Portability =="
$userPathRegex = New-Object System.Text.RegularExpressions.Regex(
    ('([A-Za-z]:[\\/]+Users[\\/]+' + [regex]::Escape([Environment]::UserName) + ')'),
    [System.Text.RegularExpressions.RegexOptions]::IgnoreCase)
$portable = $true
foreach ($f in $repoFiles) {
    try {
        $text = Read-Utf8Text -Path $f.FullName
    } catch {
        Assert-True $false ("Could not read file: {0}" -f (Get-RelativePath -Path $f.FullName))
        $portable = $false
        continue
    }
    if ($userPathRegex.IsMatch($text)) {
        Assert-True $false ("Hardcoded machine path for current user in {0}" -f (Get-RelativePath -Path $f.FullName))
        $portable = $false
    }
}
Assert-True $portable ("No hardcoded user paths in {0} files" -f $repoFiles.Count)

# --- 5. Git executable mode checks ---
Write-Host "`n== Git executable permissions =="
$execTargets = @('setup', 'dotagents/scripts/sync.sh', '.githooks/post-merge', '.githooks/post-rewrite')
$gitCmd = Get-Command git -ErrorAction SilentlyContinue
if ((Test-Path -LiteralPath (Join-Path $RepoRoot '.git')) -and ($null -ne $gitCmd)) {
    foreach ($rel in $execTargets) {
        $lsOut = (& $gitCmd.Source -C $RepoRoot ls-files -s -- $rel 2>$null)
        $isExec = ($LASTEXITCODE -eq 0) -and (-not [string]::IsNullOrWhiteSpace($lsOut)) -and ($lsOut -match '^100755\s')
        Assert-True $isExec ("{0}: git mode is 100755" -f $rel)
    }
} else {
    Write-Host "[SKIP] Git mode check skipped (not a git checkout or git missing)"
}

# --- 6. Delegate to dotagents/scripts/validate.ps1 ---
Write-Host "`n== dotagents validation =="
$dotagentsValidate = Join-Path $RepoRoot 'dotagents\scripts\validate.ps1'
if (-not (Test-Path -LiteralPath $dotagentsValidate -PathType Leaf)) {
    Assert-True $false 'dotagents/scripts/validate.ps1 exists'
} else {
    & $dotagentsValidate -SkipGlobalCheck:$SkipGlobalCheck
    Assert-True ($LASTEXITCODE -eq 0) 'dotagents/scripts/validate.ps1 passed'
}

# --- 7. Root local state & wiring ---
Write-Host "`n== Root global wiring =="
if ($SkipGlobalCheck) {
    Write-Host "[SKIP] Root global wiring checks skipped (-SkipGlobalCheck)"
} else {
    $statePath = Join-Path $RepoRoot '.dotfiles-state.json'
    if (Test-Path -LiteralPath $statePath -PathType Leaf) {
        Assert-True (-not (Test-HasBom -Path $statePath)) '.dotfiles-state.json has no BOM'
        if ((Test-Path -LiteralPath (Join-Path $RepoRoot '.git')) -and ($null -ne $gitCmd)) {
            $hooksPath = (& $gitCmd.Source -C $RepoRoot config --local --get core.hooksPath 2>$null)
            Assert-True ($hooksPath -eq '.githooks') 'git config --local core.hooksPath is .githooks'
        }
        try {
            $state = (Read-Utf8Text -Path $statePath) | ConvertFrom-Json
            $savedMods = @($state.modules)
            if ($savedMods -contains 'nvim') {
                $nvimLink = Join-Path $env:LOCALAPPDATA 'nvim'
                $nvimTarget = Get-NormalizedPath -Path (Join-Path $RepoRoot 'nvim')
                $item = Get-Item -LiteralPath $nvimLink -Force -ErrorAction SilentlyContinue
                $isReparse = ($null -ne $item) -and (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0)
                Assert-True ($isReparse -and ((Get-LinkTargetPath -Item $item) -eq $nvimTarget)) '~/.AppData/Local/nvim junction points to dotfiles/nvim'
            }
        } catch {
            Assert-True $false ("Could not parse .dotfiles-state.json: " + $_.Exception.Message)
        }
    } else {
        Write-Host "[SKIP] .dotfiles-state.json not present yet (run ./setup)"
    }
}

Write-Host ""
Write-Host ("Root summary: {0} passed, {1} failed" -f $script:PassCount, $script:FailCount)
if ($script:FailCount -gt 0) { exit 1 }
exit 0
