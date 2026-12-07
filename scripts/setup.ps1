$ErrorActionPreference = 'Continue'
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
. (Join-Path $RepoRoot 'dotagents\scripts\_common.ps1')

$StateFile = Join-Path $RepoRoot '.dotfiles-state.json'

$ModuleRegistry = @(
    [PSCustomObject]@{
        Name        = 'dotagents'
        Description = 'Agent rules, skills, hooks, and OpenCode defaults'
    },
    [PSCustomObject]@{
        Name        = 'nvim'
        Description = 'Neovim (LazyVim) configuration'
    }
)

function Show-Help {
    Write-Host "setup - cross-platform dotfiles setup, update, and validation"
    Write-Host ""
    Write-Host "Usage:"
    Write-Host "  ./setup                         Interactive module selection and apply"
    Write-Host "  ./setup --all                   Apply all modules without prompt (-a)"
    Write-Host "  ./setup nvim                    Apply specific module(s) by name"
    Write-Host "  ./setup dotagents nvim          Apply multiple modules"
    Write-Host "  ./setup --modules dotagents,nvim Apply comma-separated modules (-m)"
    Write-Host "  ./setup --check                 Check status without making changes"
    Write-Host "  ./setup --update                git pull --ff-only and sync saved modules (-u)"
    Write-Host "  ./setup --validate              Run validation checks (add --skip-global for local only)"
    Write-Host "  ./setup --skip-hook             Do not configure git core.hooksPath"
    Write-Host "  ./setup --skip-claude           Skip ~/.claude/skills junction (dotagents)"
    Write-Host "  ./setup --help                  Show this help (-h)"
    Write-Host ""
    Write-Host "Available modules:"
    foreach ($entry in $ModuleRegistry) {
        Write-Host ("  - {0,-12} {1}" -f $entry.Name, $entry.Description)
    }
}

# Parse unified CLI arguments ($args) cleanly for Windows PowerShell 5.1 & PS 7
$All = $false
$CheckOnly = $false
$Update = $false
$ValidateMode = $false
$SkipGlobal = $false
$SyncSaved = $false
$SkipHook = $false
$SkipClaude = $false
$Help = $false
$RawModuleTokens = New-Object System.Collections.Generic.List[string]

$positionalOnly = $false
$i = 0
while ($i -lt $args.Count) {
    $arg = [string]$args[$i]
    if ($positionalOnly) {
        $RawModuleTokens.Add($arg)
        $i++
        continue
    }
    if ($arg -eq '--') {
        $positionalOnly = $true
        $i++
        continue
    }
    switch -Regex ($arg) {
        '^(--help|-h|-Help|-\?)$' { $Help = $true; break }
        '^(--all|-a|-All)$' { $All = $true; break }
        '^(--check|-CheckOnly)$' { $CheckOnly = $true; break }
        '^(--update|-u|-Update)$' { $Update = $true; break }
        '^(--validate|-Validate)$' { $ValidateMode = $true; break }
        '^(--skip-global|-SkipGlobal|-SkipGlobalCheck)$' { $SkipGlobal = $true; break }
        '^(--sync-saved|-SyncSaved)$' { $SyncSaved = $true; break }
        '^(--skip-hook|-SkipHook)$' { $SkipHook = $true; break }
        '^(--skip-claude|-SkipClaude)$' { $SkipClaude = $true; break }
        '^(--modules|-m|-Modules)$' {
            if (($i + 1) -ge $args.Count) {
                [Console]::Error.WriteLine("Missing value for $arg")
                exit 1
            }
            $i++
            $RawModuleTokens.Add([string]$args[$i])
            break
        }
        '^(--modules|-m|-Modules)=(.*)$' {
            $RawModuleTokens.Add($Matches[2])
            break
        }
        '^-' {
            [Console]::Error.WriteLine("Unknown option: $arg")
            Show-Help
            exit 1
        }
        default {
            $RawModuleTokens.Add($arg)
            break
        }
    }
    $i++
}

if ($Help) {
    Show-Help
    exit 0
}

if ($SkipGlobal -and (-not $ValidateMode)) {
    [Console]::Error.WriteLine("--skip-global can only be used with --validate.")
    exit 1
}

if ($ValidateMode) {
    if ($All -or ($RawModuleTokens.Count -gt 0) -or $Update -or $SyncSaved -or $CheckOnly) {
        [Console]::Error.WriteLine("Cannot combine --validate with setup/update/check flags or module arguments.")
        exit 1
    }
    $validateScript = Join-Path $RepoRoot 'scripts\validate.ps1'
    if (-not (Test-Path -LiteralPath $validateScript -PathType Leaf)) {
        [Console]::Error.WriteLine("Validation script missing: $validateScript")
        exit 1
    }
    & $validateScript -SkipGlobalCheck:$SkipGlobal
    exit $LASTEXITCODE
}

function Get-RegisteredModuleNames {
    $list = New-Object System.Collections.Generic.List[string]
    foreach ($entry in $ModuleRegistry) { $list.Add($entry.Name) }
    return ,([string[]]$list.ToArray())
}

function Resolve-ModuleSelection {
    param([string[]]$RawModules)
    $validNames = @($ModuleRegistry | ForEach-Object { $_.Name })
    $tokens = New-Object System.Collections.Generic.List[string]
    foreach ($item in @($RawModules)) {
        if ([string]::IsNullOrWhiteSpace($item)) { continue }
        foreach ($part in ($item -split ',')) {
            $trimmed = $part.Trim()
            if (-not [string]::IsNullOrWhiteSpace($trimmed)) {
                $tokens.Add($trimmed)
            }
        }
    }
    $resolved = New-Object System.Collections.Generic.List[string]
    foreach ($token in $tokens) {
        $matched = $null
        foreach ($valid in $validNames) {
            if ($valid.Equals($token, [System.StringComparison]::OrdinalIgnoreCase)) {
                $matched = $valid
                break
            }
        }
        if ($null -eq $matched) {
            throw ("Unknown module '{0}'. Valid modules: {1}" -f $token, ($validNames -join ', '))
        }
        if (-not $resolved.Contains($matched)) {
            $resolved.Add($matched)
        }
    }
    return [PSCustomObject]@{ Modules = [string[]]$resolved.ToArray() }
}

function Read-SavedState {
    if (-not (Test-Path -LiteralPath $StateFile -PathType Leaf)) {
        return [PSCustomObject]@{ Found = $false; Modules = [string[]]@() }
    }
    try {
        $text = Read-Utf8Text -Path $StateFile
        $data = $text | ConvertFrom-Json
        if ($null -eq $data -or $null -eq $data.PSObject.Properties['modules']) {
            return [PSCustomObject]@{ Found = $true; Modules = [string[]]@() }
        }
        $res = Resolve-ModuleSelection -RawModules @($data.modules)
        return [PSCustomObject]@{ Found = ($res.Modules.Count -gt 0); Modules = [string[]]$res.Modules }
    } catch {
        Write-Warning ("Could not read {0}: {1}" -f $StateFile, $_.Exception.Message)
        return [PSCustomObject]@{ Found = $false; Modules = [string[]]@() }
    }
}

function Save-ModulesState {
    param([string[]]$SelectedModules)
    $items = @($SelectedModules | ForEach-Object {
        '"' + ($_ -replace '\\', '\\' -replace '"', '\"') + '"'
    })
    $json = "{`n  `"modules`": [`n"
    if ($items.Count -gt 0) {
        $json += "    " + ($items -join ",`n    ") + "`n"
    }
    $json += "  ]`n}`n"
    Write-Utf8NoBom -Path $StateFile -Text $json
}

function Select-ModulesInteractive {
    param([string[]]$InitialSelection)
    $selectedSet = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
    foreach ($m in @($InitialSelection)) {
        [void]$selectedSet.Add($m)
    }

    $isRedirected = [Console]::IsInputRedirected
    $hadInput = $false

    while ($true) {
        Write-Host ""
        Write-Host ("Dotfiles setup ({0})" -f $RepoRoot)
        for ($idx = 0; $idx -lt $ModuleRegistry.Count; $idx++) {
            $entry = $ModuleRegistry[$idx]
            $mark = '[ ]'
            if ($selectedSet.Contains($entry.Name)) { $mark = '[x]' }
            Write-Host ("  [{0}] {1} {2,-12} - {3}" -f ($idx + 1), $mark, $entry.Name, $entry.Description)
        }
        $prompt = "Select modules (1-{0} to toggle, 'a'=all, 'n'=none, 'q'=quit, Enter=apply): " -f $ModuleRegistry.Count
        if ($isRedirected) {
            Write-Host -NoNewline $prompt
            $rawLine = [Console]::In.ReadLine()
            Write-Host ""
            if ($null -eq $rawLine) {
                if ($hadInput) {
                    if ($selectedSet.Count -gt 0) { break }
                    Write-Host "No modules selected at EOF; cancelled."
                    return [PSCustomObject]@{ Action = 'cancel'; Modules = [string[]]@() }
                }
                [Console]::Error.WriteLine("Interactive input ended immediately (EOF). Use --all or module names.")
                return [PSCustomObject]@{ Action = 'error'; Modules = [string[]]@() }
            }
        } else {
            $rawLine = Read-Host -Prompt $prompt
            if ($null -eq $rawLine) { $rawLine = '' }
        }
        $hadInput = $true
        $trimmed = $rawLine.Trim()

        if ($trimmed -eq '') {
            if ($selectedSet.Count -eq 0) {
                Write-Host "At least one module must be selected (or enter 'q' to cancel)."
                continue
            }
            break
        }
        if ($trimmed -match '^(q|quit)$') {
            Write-Host "Cancelled."
            return [PSCustomObject]@{ Action = 'cancel'; Modules = [string[]]@() }
        }
        if ($trimmed -match '^(a|all)$') {
            foreach ($entry in $ModuleRegistry) { [void]$selectedSet.Add($entry.Name) }
            continue
        }
        if ($trimmed -match '^(n|none)$') {
            $selectedSet.Clear()
            continue
        }

        $tokens = @($trimmed -split '[\s,]+' | Where-Object { $_ -ne '' })
        foreach ($tok in $tokens) {
            $num = 0
            if ([int]::TryParse($tok, [ref]$num) -and ($num -ge 1) -and ($num -le $ModuleRegistry.Count)) {
                $name = $ModuleRegistry[$num - 1].Name
                if ($selectedSet.Contains($name)) {
                    [void]$selectedSet.Remove($name)
                } else {
                    [void]$selectedSet.Add($name)
                }
            } else {
                Write-Host ("Invalid selection '{0}'. Enter 1-{1}, 'a', 'n', 'q', or Enter." -f $tok, $ModuleRegistry.Count)
            }
        }
    }

    $ordered = New-Object System.Collections.Generic.List[string]
    foreach ($entry in $ModuleRegistry) {
        if ($selectedSet.Contains($entry.Name)) {
            $ordered.Add($entry.Name)
        }
    }
    return [PSCustomObject]@{ Action = 'apply'; Modules = [string[]]$ordered.ToArray() }
}

function Sync-DirectoryJunction {
    param(
        [string]$Component,
        [string]$LinkPath,
        [string]$TargetPath,
        [switch]$CheckOnly
    )
    if (-not (Test-Path -LiteralPath $TargetPath -PathType Container)) {
        return [PSCustomObject]@{ Component = $Component; Target = $LinkPath; Status = '[ERROR]'; Detail = "Source missing: $TargetPath" }
    }
    $expectedTarget = Get-NormalizedPath -Path $TargetPath
    $item = Get-Item -LiteralPath $LinkPath -Force -ErrorAction SilentlyContinue
    if ($null -eq $item) {
        if ($CheckOnly) {
            return [PSCustomObject]@{ Component = $Component; Target = $LinkPath; Status = '[PENDING]'; Detail = 'Junction missing' }
        }
        try {
            $parent = Split-Path -Parent $LinkPath
            if (-not (Test-Path -LiteralPath $parent -PathType Container)) {
                New-Item -ItemType Directory -Path $parent -Force -ErrorAction Stop | Out-Null
            }
            New-Item -ItemType Junction -Path $LinkPath -Target $TargetPath -ErrorAction Stop | Out-Null
            return [PSCustomObject]@{ Component = $Component; Target = $LinkPath; Status = '[UPDATED]'; Detail = ("Junction -> " + $TargetPath) }
        } catch {
            return [PSCustomObject]@{ Component = $Component; Target = $LinkPath; Status = '[ERROR]'; Detail = ("Failed to create junction: " + $_.Exception.Message) }
        }
    }
    if ((($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -eq 0)) {
        if ($CheckOnly) {
            return [PSCustomObject]@{ Component = $Component; Target = $LinkPath; Status = '[PENDING]'; Detail = 'Real directory/file exists; will back up to *.bak.<timestamp> and link' }
        }
        try {
            $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
            $bakPath = "$LinkPath.bak.$stamp"
            $suffix = 1
            while ($null -ne (Get-Item -LiteralPath $bakPath -Force -ErrorAction SilentlyContinue)) {
                $bakPath = "$LinkPath.bak.$stamp-$suffix"
                $suffix++
            }
            Move-Item -LiteralPath $LinkPath -Destination $bakPath -Force -ErrorAction Stop
            New-Item -ItemType Junction -Path $LinkPath -Target $TargetPath -ErrorAction Stop | Out-Null
            return [PSCustomObject]@{ Component = $Component; Target = $LinkPath; Status = '[UPDATED]'; Detail = ("Backed up to $bakPath; Junction -> " + $TargetPath) }
        } catch {
            return [PSCustomObject]@{ Component = $Component; Target = $LinkPath; Status = '[ERROR]'; Detail = ("Failed to back up and create junction (close any open terminal/editor using it): " + $_.Exception.Message) }
        }
    }
    $currentTarget = Get-LinkTargetPath -Item $item
    if (($currentTarget -ne '') -and ($currentTarget -eq $expectedTarget)) {
        return [PSCustomObject]@{ Component = $Component; Target = $LinkPath; Status = '[OK]'; Detail = 'Junction points to target' }
    }
    if ($CheckOnly) {
        $detail = 'Junction points elsewhere'
        if ($currentTarget -ne '') { $detail = "Junction points elsewhere: $currentTarget" }
        return [PSCustomObject]@{ Component = $Component; Target = $LinkPath; Status = '[PENDING]'; Detail = $detail }
    }
    try {
        if ($item.PSIsContainer) { [System.IO.Directory]::Delete($LinkPath) } else { [System.IO.File]::Delete($LinkPath) }
        New-Item -ItemType Junction -Path $LinkPath -Target $TargetPath -ErrorAction Stop | Out-Null
        return [PSCustomObject]@{ Component = $Component; Target = $LinkPath; Status = '[UPDATED]'; Detail = ("Junction -> " + $TargetPath) }
    } catch {
        return [PSCustomObject]@{ Component = $Component; Target = $LinkPath; Status = '[ERROR]'; Detail = ("Failed to replace junction: " + $_.Exception.Message) }
    }
}

function Invoke-ModuleSync {
    param([string]$ModuleName, [switch]$CheckOnly, [switch]$SkipClaude)
    switch ($ModuleName) {
        'dotagents' {
            $syncScript = Join-Path $RepoRoot 'dotagents\scripts\sync.ps1'
            if (-not (Test-Path -LiteralPath $syncScript -PathType Leaf)) {
                return [PSCustomObject]@{
                    Success = $false
                    Results = @([PSCustomObject]@{ Component = 'dotagents'; Target = $syncScript; Status = '[ERROR]'; Detail = 'sync.ps1 missing' })
                }
            }
            & $syncScript -CheckOnly:$CheckOnly -SkipClaude:$SkipClaude -BackupExisting
            $exitCode = $LASTEXITCODE
            return [PSCustomObject]@{
                Success = ($exitCode -eq 0)
                Results = @([PSCustomObject]@{
                    Component = 'dotagents'
                    Target    = (Join-Path $RepoRoot 'dotagents')
                    Status    = $(if ($exitCode -eq 0) { '[DONE]' } else { '[ERROR]' })
                    Detail    = $(if ($exitCode -eq 0) { 'dotagents sync completed' } else { "dotagents sync failed (exit $exitCode)" })
                })
            }
        }
        'nvim' {
            if ([string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
                return [PSCustomObject]@{
                    Success = $false
                    Results = @([PSCustomObject]@{ Component = 'nvim config'; Target = '%LOCALAPPDATA%\nvim'; Status = '[ERROR]'; Detail = 'LOCALAPPDATA is not set' })
                }
            }
            $res = Sync-DirectoryJunction -Component 'nvim config' -LinkPath (Join-Path $env:LOCALAPPDATA 'nvim') -TargetPath (Join-Path $RepoRoot 'nvim') -CheckOnly:$CheckOnly
            return [PSCustomObject]@{
                Success = ($res.Status -ne '[ERROR]')
                Results = @($res)
            }
        }
        default {
            return [PSCustomObject]@{
                Success = $false
                Results = @([PSCustomObject]@{ Component = $ModuleName; Target = ''; Status = '[ERROR]'; Detail = 'No handler registered' })
            }
        }
    }
}

# --- Validate flag combinations ---
$hasExplicitModules = ($RawModuleTokens.Count -gt 0)
if ($All -and $hasExplicitModules) {
    [Console]::Error.WriteLine("Cannot combine --all and explicit module names.")
    exit 1
}
if ($SyncSaved -and ($All -or $hasExplicitModules -or $Update)) {
    [Console]::Error.WriteLine("Cannot combine --sync-saved with --all, module names, or --update.")
    exit 1
}

[string[]]$explicitSelected = $null
if ($All) {
    $explicitSelected = [string[]]@($ModuleRegistry | ForEach-Object { $_.Name })
} elseif ($hasExplicitModules) {
    try {
        $resolvedObj = Resolve-ModuleSelection -RawModules $RawModuleTokens.ToArray()
        if ($resolvedObj.Modules.Count -eq 0) {
            [Console]::Error.WriteLine("No valid modules specified.")
            exit 1
        }
        $explicitSelected = [string[]]$resolvedObj.Modules
    } catch {
        [Console]::Error.WriteLine($_.Exception.Message)
        exit 1
    }
}

# --- Update flow (git pull --ff-only) ---
if ($Update) {
    if (-not (Test-Path -LiteralPath (Join-Path $RepoRoot '.git'))) {
        [Console]::Error.WriteLine(("Not a git repository: {0}" -f $RepoRoot))
        exit 1
    }
    $gitCmd = Get-Command git -ErrorAction SilentlyContinue
    if ($null -eq $gitCmd) {
        [Console]::Error.WriteLine("git command not found in PATH.")
        exit 1
    }
    $prevSkipHook = $env:DOTFILES_SKIP_HOOK
    $env:DOTFILES_SKIP_HOOK = '1'
    try {
        & $gitCmd.Source -C $RepoRoot pull --ff-only
        if ($LASTEXITCODE -ne 0) {
            [Console]::Error.WriteLine(("git pull --ff-only failed (exit {0}). Resolve conflicts before syncing." -f $LASTEXITCODE))
            exit 1
        }
    } finally {
        if ($null -eq $prevSkipHook) {
            Remove-Item Env:DOTFILES_SKIP_HOOK -ErrorAction SilentlyContinue
        } else {
            $env:DOTFILES_SKIP_HOOK = $prevSkipHook
        }
    }
}

# --- Resolve modules to act on ---
[string[]]$selectedModules = @()
if ($SyncSaved) {
    $savedState = Read-SavedState
    if (-not $savedState.Found) { exit 0 }
    $selectedModules = [string[]]$savedState.Modules
} elseif ($null -ne $explicitSelected) {
    $selectedModules = [string[]]$explicitSelected
} elseif ($Update) {
    $savedState = Read-SavedState
    if (-not $savedState.Found) {
        Write-Host "Pull succeeded, but no saved selection (.dotfiles-state.json) was found. Run ./setup to choose modules."
        exit 0
    }
    $selectedModules = [string[]]$savedState.Modules
} elseif ($CheckOnly) {
    $savedState = Read-SavedState
    if ($savedState.Found) {
        $selectedModules = [string[]]$savedState.Modules
    } else {
        $selectedModules = [string[]]@($ModuleRegistry | ForEach-Object { $_.Name })
    }
} else {
    $savedState = Read-SavedState
    $initial = if ($savedState.Found) { [string[]]$savedState.Modules } else { [string[]]@($ModuleRegistry | ForEach-Object { $_.Name }) }
    $choice = Select-ModulesInteractive -InitialSelection $initial
    if ($choice.Action -eq 'cancel') { exit 0 }
    if ($choice.Action -eq 'error') { exit 1 }
    $selectedModules = [string[]]$choice.Modules
}

# --- Execute selected modules ---
$allResults = @()
$allSucceeded = $true
foreach ($mod in $selectedModules) {
    $outcome = Invoke-ModuleSync -ModuleName $mod -CheckOnly:$CheckOnly -SkipClaude:$SkipClaude
    $allResults += $outcome.Results
    if (-not $outcome.Success) {
        $allSucceeded = $false
    }
}

# --- Bookkeeping (state + git hook) ---
if ((-not $CheckOnly) -and $allSucceeded) {
    if (-not $SyncSaved) {
        Save-ModulesState -SelectedModules $selectedModules
    }
    if ((-not $SkipHook) -and (Test-Path -LiteralPath (Join-Path $RepoRoot '.git'))) {
        $gitCmd = Get-Command git -ErrorAction SilentlyContinue
        if ($null -ne $gitCmd) {
            $currentHooksPath = (& $gitCmd.Source -C $RepoRoot config --local --get core.hooksPath 2>$null)
            if ($currentHooksPath -ne '.githooks') {
                & $gitCmd.Source -C $RepoRoot config --local core.hooksPath .githooks
                if ($LASTEXITCODE -ne 0) {
                    Write-Warning "Failed to configure git core.hooksPath = .githooks"
                }
            }
        }
    }
}

$modeLabel = if ($CheckOnly) { 'check-only' } else { 'apply' }
Write-Host ""
Write-Host ("Dotfiles setup summary ({0}) - modules: {1}" -f $modeLabel, ($selectedModules -join ', '))
$allResults | Format-Table -AutoSize Component, Target, Status, Detail | Out-String -Width 4096 | Write-Host

if (-not $allSucceeded) { exit 1 }
exit 0
