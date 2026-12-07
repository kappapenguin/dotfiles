[CmdletBinding()]
param(
    [switch]$CheckOnly,
    [switch]$SkipClaude,
    [switch]$BackupExisting,
    [switch]$Help
)

if ($Help) {
    Write-Host "sync.ps1 - wire this repository's .agents/ into global agent environments"
    Write-Host ""
    Write-Host "Usage:"
    Write-Host "  .\scripts\sync.ps1                  Apply (existing files are backed up to *.bak)"
    Write-Host "  .\scripts\sync.ps1 -CheckOnly       Report [OK]/[PENDING]/[ERROR] without writing"
    Write-Host "  .\scripts\sync.ps1 -SkipClaude      Do not manage the ~/.claude/skills junction"
    Write-Host "  .\scripts\sync.ps1 -BackupExisting  Back up existing real directories/files before linking"
    Write-Host "  .\scripts\sync.ps1 -Help            Show this help"
    Write-Host ""
    Write-Host "Targets: ~/.gemini/config/{skills,rules,hooks}.json, ~/.agents/skills, ~/.claude/skills,"
    Write-Host "         ~/.config/opencode/opencode.jsonc"
    exit 0
}

. (Join-Path $PSScriptRoot '_common.ps1')

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRootSlash = $RepoRoot -replace '\\', '/'
$results = @()

function New-Result {
    param([string]$Component, [string]$Target, [string]$Status, [string]$Detail)
    [PSCustomObject]@{ Component = $Component; Target = $Target; Status = $Status; Detail = $Detail }
}

# Reads a JSON/JSONC file into @{ Exists; Object; Compressed; Error } for diffing.
function Get-JsonState {
    param([string]$Path)
    $state = @{ Exists = $false; Object = $null; Compressed = ''; Error = '' }
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $state }
    $state.Exists = $true
    try {
        $object = ConvertFrom-Jsonc -Text (Read-Utf8Text -Path $Path)
        if ($null -eq $object) { $object = [PSCustomObject]@{} }
        $state.Object = $object
        $state.Compressed = Get-CompressedJson -Object $object
    } catch { $state.Error = $_.Exception.Message }
    return $state
}

# One writer for every JSON/JSONC target: diff, -CheckOnly, .bak, no-BOM write, round-trip check.
function Sync-JsonObject {
    param(
        [string]$Component,
        [string]$Path,
        [object]$DesiredObject,
        [string]$ExistingCompressed = '',
        [string]$ParseError = '',
        [switch]$CheckOnly,
        [string]$OkDetail = 'Content matches',
        [string]$CreateDetail = 'Written (UTF-8, no BOM)',
        [string]$UpdateDetail = 'Written (UTF-8, no BOM)'
    )
    if ($ParseError -ne '') {
        return New-Result $Component $Path '[ERROR]' ("Cannot parse existing JSON: " + $ParseError)
    }
    $exists = Test-Path -LiteralPath $Path -PathType Leaf
    if ($exists) {
        $hasBom = Test-HasBom -Path $Path
        $upToDate = ($ExistingCompressed -ne '') -and (-not $hasBom) -and ($ExistingCompressed -eq (Get-CompressedJson -Object $DesiredObject))
        if ($upToDate) { return New-Result $Component $Path '[OK]' $OkDetail }
        if ($CheckOnly) {
            $detail = 'Content differs'
            if ($hasBom) { $detail = 'Unexpected BOM' }
            return New-Result $Component $Path '[PENDING]' $detail
        }
    } elseif ($CheckOnly) {
        return New-Result $Component $Path '[PENDING]' 'File missing'
    }
    $detail = $UpdateDetail
    if (-not $exists) { $detail = $CreateDetail }
    try {
        $parent = Split-Path -Parent $Path
        if (-not (Test-Path -LiteralPath $parent -PathType Container)) {
            New-Item -ItemType Directory -Path $parent -Force -ErrorAction Stop | Out-Null
        }
        if ($exists) { Copy-Item -LiteralPath $Path -Destination ($Path + '.bak') -Force -ErrorAction Stop }
        $text = (ConvertTo-Json -InputObject $DesiredObject -Depth 20) + "`r`n"
        $null = $text | ConvertFrom-Json
        Write-Utf8NoBom -Path $Path -Text $text
        return New-Result $Component $Path '[UPDATED]' $detail
    } catch {
        return New-Result $Component $Path '[ERROR]' ("Failed to write JSON: " + $_.Exception.Message)
    }
}

function Sync-Link {
    param([string]$Component, [string]$LinkPath, [string]$TargetPath, [string]$ExpectedTarget, [switch]$CheckOnly, [switch]$BackupExisting)
    $item = Get-Item -LiteralPath $LinkPath -Force -ErrorAction SilentlyContinue
    if ($null -eq $item) {
        if ($CheckOnly) { return New-Result $Component $LinkPath '[PENDING]' 'Junction missing' }
        try {
            $parent = Split-Path -Parent $LinkPath
            if (-not (Test-Path -LiteralPath $parent -PathType Container)) {
                New-Item -ItemType Directory -Path $parent -Force -ErrorAction Stop | Out-Null
            }
            New-Item -ItemType Junction -Path $LinkPath -Target $TargetPath -ErrorAction Stop | Out-Null
            return New-Result $Component $LinkPath '[UPDATED]' ("Junction -> " + $TargetPath)
        } catch {
            return New-Result $Component $LinkPath '[ERROR]' ("Failed to create junction: " + $_.Exception.Message)
        }
    }
    if ((($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -eq 0)) {
        if (-not $BackupExisting) {
            return New-Result $Component $LinkPath '[ERROR]' 'Real directory/file exists; refusing to delete'
        }
        if ($CheckOnly) {
            return New-Result $Component $LinkPath '[PENDING]' 'Real directory/file exists; will back up to *.bak.<timestamp> and link'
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
            return New-Result $Component $LinkPath '[UPDATED]' ("Backed up to $bakPath; Junction -> " + $TargetPath)
        } catch {
            return New-Result $Component $LinkPath '[ERROR]' ("Failed to back up and create junction: " + $_.Exception.Message)
        }
    }
    $currentTarget = Get-LinkTargetPath -Item $item
    if (($currentTarget -ne '') -and ($currentTarget -eq $ExpectedTarget)) {
        return New-Result $Component $LinkPath '[OK]' 'Junction points to target'
    }
    if ($CheckOnly) {
        $detail = 'Junction points elsewhere'
        if ($currentTarget -ne '') { $detail = "Junction points elsewhere: $currentTarget" }
        return New-Result $Component $LinkPath '[PENDING]' $detail
    }
    try {
        if ($item.PSIsContainer) { [System.IO.Directory]::Delete($LinkPath) } else { [System.IO.File]::Delete($LinkPath) }
        New-Item -ItemType Junction -Path $LinkPath -Target $TargetPath -ErrorAction Stop | Out-Null
        return New-Result $Component $LinkPath '[UPDATED]' ("Junction -> " + $TargetPath)
    } catch {
        return New-Result $Component $LinkPath '[ERROR]' ("Failed to replace junction: " + $_.Exception.Message)
    }
}

# --- Step A - Antigravity global manifests and SessionStart hook ---
$geminiDir = Join-Path $env:USERPROFILE '.gemini\config'
$skillsPath = Join-Path $geminiDir 'skills.json'
$rulesPath = Join-Path $geminiDir 'rules.json'
$hooksPath = Join-Path $geminiDir 'hooks.json'

$skillsObject = [PSCustomObject]@{ entries = @([PSCustomObject]@{ path = "$RepoRootSlash/.agents/skills" }) }
$rulesObject = [PSCustomObject]@{ entries = @(
    [PSCustomObject]@{ path = "$RepoRootSlash/.agents/rules/common" },
    [PSCustomObject]@{ path = "$RepoRootSlash/.agents/rules/commander" }
) }

$skillsState = Get-JsonState -Path $skillsPath
$results += Sync-JsonObject -Component 'Antigravity skills.json' -Path $skillsPath -DesiredObject $skillsObject -ExistingCompressed $skillsState.Compressed -CheckOnly:$CheckOnly
$rulesState = Get-JsonState -Path $rulesPath
$results += Sync-JsonObject -Component 'Antigravity rules.json' -Path $rulesPath -DesiredObject $rulesObject -ExistingCompressed $rulesState.Compressed -CheckOnly:$CheckOnly

$hooksState = Get-JsonState -Path $hooksPath
$hooksObject = $hooksState.Object
if ($null -eq $hooksObject) { $hooksObject = [PSCustomObject]@{} }
if ($hooksState.Error -eq '') {
    $hookCommand = 'node "' + $RepoRootSlash + '/.agents/hooks/session-start.mjs"'
    if ($null -ne $hooksObject.PSObject.Properties['agentcontrol-session-start']) {
        $hooksObject.PSObject.Properties.Remove('agentcontrol-session-start')
    }
    $hooksObject | Add-Member -Force -NotePropertyName 'dotagents-session-start' -NotePropertyValue ([PSCustomObject]@{
        SessionStart = @([PSCustomObject]@{ type = 'command'; command = $hookCommand; timeout = 5 })
    })
}
$results += Sync-JsonObject -Component 'Antigravity hooks.json' -Path $hooksPath -DesiredObject $hooksObject -ExistingCompressed $hooksState.Compressed -ParseError $hooksState.Error -CheckOnly:$CheckOnly -OkDetail 'SessionStart hook already current' -CreateDetail 'Created with SessionStart hook' -UpdateDetail 'Upserted SessionStart hook (backup written)'

# --- Step B - Cross-editor directory junctions ---
$skillsTargetPath = Join-Path $RepoRoot '.agents\skills'
$skillsTargetNormalized = Get-NormalizedPath -Path $skillsTargetPath
$linkSpecs = @([PSCustomObject]@{ Component = 'Generic agents skill link'; Path = (Join-Path $env:USERPROFILE '.agents\skills') })
if (-not $SkipClaude) {
    $linkSpecs += [PSCustomObject]@{ Component = 'Claude skill link'; Path = (Join-Path $env:USERPROFILE '.claude\skills') }
}
foreach ($linkSpec in $linkSpecs) {
    $results += Sync-Link -Component $linkSpec.Component -LinkPath $linkSpec.Path -TargetPath $skillsTargetPath -ExpectedTarget $skillsTargetNormalized -CheckOnly:$CheckOnly -BackupExisting:$BackupExisting
}

# --- Step C - OpenCode global opencode.jsonc defaults and rules/common instructions ---
$commonRulesDir = Join-Path $RepoRoot '.agents\rules\common'
$commonRulePaths = @()
if (Test-Path -LiteralPath $commonRulesDir -PathType Container) {
    $commonRulePaths = @(Get-ChildItem -LiteralPath $commonRulesDir -Filter '*.md' -File | Sort-Object Name | ForEach-Object { $_.FullName -replace '\\', '/' })
}
$opencodePath = Join-Path $env:USERPROFILE '.config\opencode\opencode.jsonc'
$defaultsPath = Join-Path $RepoRoot '.agents\opencode.defaults.json'
$defaults = $null
$defaultsError = ''
if (-not (Test-Path -LiteralPath $defaultsPath -PathType Leaf)) {
    $defaultsError = 'File missing'
} else {
    try {
        $defaults = (Read-Utf8Text -Path $defaultsPath) | ConvertFrom-Json
        if ($null -eq $defaults) { $defaultsError = 'Empty JSON document' }
    } catch { $defaultsError = 'Invalid JSON: ' + $_.Exception.Message }
}

$opencodeState = $null
if ($defaultsError -eq '') { $opencodeState = Get-JsonState -Path $opencodePath }

if ($defaultsError -ne '') {
    $results += New-Result 'OpenCode defaults' $defaultsPath '[ERROR]' $defaultsError
} elseif ($opencodeState.Error -ne '') {
    $results += New-Result 'OpenCode instructions' $opencodePath '[ERROR]' ("Cannot parse existing JSONC: " + $opencodeState.Error)
} else {
    $opencodeObject = $opencodeState.Object
    if ($null -eq $opencodeObject) { $opencodeObject = [PSCustomObject]@{ '$schema' = 'https://opencode.ai/config.json' } }
    try {
        $instructions = New-Object System.Collections.Generic.List[string]
        $rulesPrefix = $RepoRootSlash + '/.agents/rules/'
        foreach ($entry in @($opencodeObject.instructions)) {
            if ($null -eq $entry) { continue }
            $entryText = [string]$entry
            $normalizedEntry = $entryText -replace '\\', '/'
            if ($normalizedEntry.StartsWith($rulesPrefix, [System.StringComparison]::OrdinalIgnoreCase)) { continue }
            if (-not ($normalizedEntry -match '^https?://')) {
                if ($normalizedEntry -match '(?:^|/)\.agents/rules/(?:common|commander)/[^/]+\.md$') {
                    $resolvedEntry = $entryText
                    if ($resolvedEntry.StartsWith('~/') -or $resolvedEntry.StartsWith('~\')) { $resolvedEntry = Join-Path $env:USERPROFILE $resolvedEntry.Substring(2) }
                    if (-not (Test-Path -LiteralPath $resolvedEntry -PathType Leaf)) { continue }
                }
            }
            $alreadyPresent = $false
            foreach ($existingEntry in $instructions) {
                if (($existingEntry -replace '\\', '/') -eq $normalizedEntry) { $alreadyPresent = $true; break }
            }
            if (-not $alreadyPresent) { $instructions.Add($entryText) }
        }
        foreach ($rulePath in $commonRulePaths) {
            if (-not $instructions.Contains($rulePath)) { $instructions.Add($rulePath) }
        }
        $opencodeObject | Add-Member -Force -NotePropertyName 'instructions' -NotePropertyValue $instructions.ToArray()

        foreach ($key in @('model', 'formatter', 'tool_output')) {
            $opencodeObject | Add-Member -Force -NotePropertyName $key -NotePropertyValue $defaults.PSObject.Properties[$key].Value
        }
        $agentsObject = $opencodeObject.agents
        if ($null -eq $agentsObject) { $agentsObject = [PSCustomObject]@{} }
        foreach ($agentProperty in @($defaults.agents.PSObject.Properties)) {
            if ($null -ne $agentProperty) { $agentsObject | Add-Member -Force -NotePropertyName $agentProperty.Name -NotePropertyValue $agentProperty.Value }
        }
        $opencodeObject | Add-Member -Force -NotePropertyName 'agents' -NotePropertyValue $agentsObject

        $policies = New-Object System.Collections.Generic.List[object]
        foreach ($policy in @($opencodeObject.policies)) {
            if ($null -ne $policy) { $policies.Add($policy) }
        }
        foreach ($policy in @($defaults.policies)) {
            if ($null -eq $policy) { continue }
            $isDuplicate = $false
            foreach ($merged in $policies) {
                if ((([string]$merged.action -eq [string]$policy.action) -and ([string]$merged.resource -eq [string]$policy.resource) -and ([string]$merged.effect -eq [string]$policy.effect))) {
                    $isDuplicate = $true
                    break
                }
            }
            if (-not $isDuplicate) { $policies.Add($policy) }
        }
        $opencodeObject | Add-Member -Force -NotePropertyName 'policies' -NotePropertyValue $policies.ToArray()

        $results += Sync-JsonObject -Component 'OpenCode instructions' -Path $opencodePath -DesiredObject $opencodeObject -ExistingCompressed $opencodeState.Compressed -CheckOnly:$CheckOnly -OkDetail 'defaults/instructions already current' -CreateDetail 'Created with defaults and rules/common instructions' -UpdateDetail 'Updated defaults and rules/common instructions (backup written)'
    } catch {
        $results += New-Result 'OpenCode instructions' $opencodePath '[ERROR]' ("Failed to build JSON: " + $_.Exception.Message)
    }
}

# --- Summary ---
$modeLabel = 'apply'
if ($CheckOnly) { $modeLabel = 'check-only' }
Write-Host ""
Write-Host ("Sync summary ({0})" -f $modeLabel)
$results | Format-Table -AutoSize Component, Target, Status, Detail | Out-String -Width 4096 | Write-Host
$errorCount = @($results | Where-Object { $_.Status -eq '[ERROR]' }).Count
if ($errorCount -gt 0) { exit 1 }
exit 0
