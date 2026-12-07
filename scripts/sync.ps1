[CmdletBinding()]
param(
    [switch]$CheckOnly,
    [switch]$SkipClaude,
    [switch]$Help
)

if ($Help) {
    Write-Host "sync.ps1 - wire this repository's .agents/ into global agent environments"
    Write-Host ""
    Write-Host "Usage:"
    Write-Host "  .\scripts\sync.ps1              Apply changes (existing files are backed up to *.bak)"
    Write-Host "  .\scripts\sync.ps1 -CheckOnly   Report [OK]/[PENDING]/[ERROR] without writing anything"
    Write-Host "  .\scripts\sync.ps1 -SkipClaude  Do not manage the ~/.claude/skills junction"
    Write-Host "  .\scripts\sync.ps1 -Help        Show this help"
    Write-Host ""
    Write-Host "Targets:"
    Write-Host "  ~/.gemini/config/skills.json"
    Write-Host "  ~/.gemini/config/rules.json"
    Write-Host "  ~/.agents/skills            (junction)"
    Write-Host "  ~/.claude/skills            (junction, unless -SkipClaude)"
    Write-Host "  ~/.config/opencode/opencode.jsonc"
    exit 0
}

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRootSlash = $RepoRoot -replace '\\', '/'
$results = @()

function New-Result {
    param(
        [string]$Component,
        [string]$Target,
        [string]$Status,
        [string]$Detail
    )
    return [PSCustomObject]@{
        Component = $Component
        Target    = $Target
        Status    = $Status
        Detail    = $Detail
    }
}

function Write-Utf8NoBom {
    param(
        [string]$Path,
        [string]$Text
    )
    $encoding = New-Object System.Text.UTF8Encoding $false
    [System.IO.File]::WriteAllText($Path, $Text, $encoding)
}

function Test-JsonEquivalent {
    param(
        [string]$ExistingText,
        [string]$DesiredText
    )
    try {
        $existingObject = $ExistingText | ConvertFrom-Json
        $desiredObject = $DesiredText | ConvertFrom-Json
        $existingCompressed = $existingObject | ConvertTo-Json -Depth 20 -Compress
        $desiredCompressed = $desiredObject | ConvertTo-Json -Depth 20 -Compress
        return ($existingCompressed -eq $desiredCompressed)
    } catch {
        return $false
    }
}

function Get-NormalizedPath {
    param([string]$Path)
    if ([string]::IsNullOrWhiteSpace($Path)) {
        return ''
    }
    $normalized = $Path
    if ($normalized.StartsWith('\\?\UNC\')) {
        $normalized = '\\' + $normalized.Substring(8)
    } elseif ($normalized.StartsWith('\\?\')) {
        $normalized = $normalized.Substring(4)
    }
    try {
        $normalized = [System.IO.Path]::GetFullPath($normalized)
    } catch {
    }
    return $normalized.TrimEnd([char]'\', [char]'/')
}

function Get-LinkTargetPath {
    param([System.IO.FileSystemInfo]$Item)
    $target = $Item.Target
    if ($null -eq $target) {
        return ''
    }
    if ($target -is [System.Array]) {
        if ($target.Count -eq 0) {
            return ''
        }
        $target = $target[0]
    }
    $targetText = [string]$target
    if ([string]::IsNullOrWhiteSpace($targetText)) {
        return ''
    }
    if (-not [System.IO.Path]::IsPathRooted($targetText)) {
        $targetText = Join-Path (Split-Path -Parent $Item.FullName) $targetText
    }
    return Get-NormalizedPath -Path $targetText
}

function Sync-JsonFile {
    param(
        [string]$Component,
        [string]$Path,
        [string]$DesiredText,
        [switch]$CheckOnly
    )
    $exists = Test-Path -LiteralPath $Path -PathType Leaf
    if ($exists) {
        $existingText = [System.IO.File]::ReadAllText($Path, [System.Text.Encoding]::UTF8)
        if (Test-JsonEquivalent -ExistingText $existingText -DesiredText $DesiredText) {
            return New-Result -Component $Component -Target $Path -Status '[OK]' -Detail 'Content matches'
        }
        if ($CheckOnly) {
            return New-Result -Component $Component -Target $Path -Status '[PENDING]' -Detail 'Content differs'
        }
        Copy-Item -LiteralPath $Path -Destination ($Path + '.bak') -Force
    } elseif ($CheckOnly) {
        return New-Result -Component $Component -Target $Path -Status '[PENDING]' -Detail 'File missing'
    }

    Write-Utf8NoBom -Path $Path -Text $DesiredText
    return New-Result -Component $Component -Target $Path -Status '[UPDATED]' -Detail 'Written (UTF-8, no BOM)'
}

function Sync-Link {
    param(
        [string]$Component,
        [string]$LinkPath,
        [string]$TargetPath,
        [string]$ExpectedTarget,
        [switch]$CheckOnly
    )

    if (-not (Test-Path -LiteralPath $LinkPath)) {
        if ($CheckOnly) {
            return New-Result -Component $Component -Target $LinkPath -Status '[PENDING]' -Detail 'Junction missing'
        }
        try {
            $parent = Split-Path -Parent $LinkPath
            if (-not (Test-Path -LiteralPath $parent -PathType Container)) {
                New-Item -ItemType Directory -Path $parent -Force | Out-Null
            }
            New-Item -ItemType Junction -Path $LinkPath -Target $TargetPath | Out-Null
            return New-Result -Component $Component -Target $LinkPath -Status '[UPDATED]' -Detail ("Junction -> " + $TargetPath)
        } catch {
            return New-Result -Component $Component -Target $LinkPath -Status '[ERROR]' -Detail ("Failed to create junction: " + $_.Exception.Message)
        }
    }

    $item = Get-Item -LiteralPath $LinkPath -Force
    $isReparsePoint = (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0)

    if (-not $isReparsePoint) {
        return New-Result -Component $Component -Target $LinkPath -Status '[ERROR]' -Detail 'Real directory/file exists; refusing to delete'
    }

    $currentTarget = Get-LinkTargetPath -Item $item
    if (($currentTarget -ne '') -and ($currentTarget -eq $ExpectedTarget)) {
        return New-Result -Component $Component -Target $LinkPath -Status '[OK]' -Detail 'Junction points to target'
    }

    if ($CheckOnly) {
        $detail = 'Junction points elsewhere'
        if ($currentTarget -ne '') {
            $detail = "Junction points elsewhere: $currentTarget"
        }
        return New-Result -Component $Component -Target $LinkPath -Status '[PENDING]' -Detail $detail
    }

    try {
        if ($item.PSIsContainer) {
            [System.IO.Directory]::Delete($LinkPath)
        } else {
            [System.IO.File]::Delete($LinkPath)
        }
        New-Item -ItemType Junction -Path $LinkPath -Target $TargetPath | Out-Null
        return New-Result -Component $Component -Target $LinkPath -Status '[UPDATED]' -Detail ("Junction -> " + $TargetPath)
    } catch {
        return New-Result -Component $Component -Target $LinkPath -Status '[ERROR]' -Detail ("Failed to replace junction: " + $_.Exception.Message)
    }
}

function Remove-JsoncExtras {
    param([string]$Text)
    if ([string]::IsNullOrEmpty($Text)) {
        return ''
    }

    $builder = New-Object System.Text.StringBuilder
    $inString = $false
    $escaped = $false
    $length = $Text.Length
    $i = 0

    while ($i -lt $length) {
        $character = $Text[$i]

        if ($inString) {
            [void]$builder.Append($character)
            if ($escaped) {
                $escaped = $false
            } elseif ($character -eq [char]'\') {
                $escaped = $true
            } elseif ($character -eq [char]'"') {
                $inString = $false
            }
            $i = $i + 1
            continue
        }

        if ($character -eq [char]'"') {
            $inString = $true
            [void]$builder.Append($character)
            $i = $i + 1
            continue
        }

        if (($character -eq [char]'/') -and (($i + 1) -lt $length) -and ($Text[$i + 1] -eq [char]'/')) {
            $i = $i + 2
            while (($i -lt $length) -and ($Text[$i] -ne "`n") -and ($Text[$i] -ne "`r")) {
                $i = $i + 1
            }
            continue
        }

        if (($character -eq [char]'/') -and (($i + 1) -lt $length) -and ($Text[$i + 1] -eq [char]'*')) {
            $i = $i + 2
            while (($i -lt ($length - 1)) -and -not (($Text[$i] -eq [char]'*') -and ($Text[$i + 1] -eq [char]'/'))) {
                $i = $i + 1
            }
            if ($i -lt $length) {
                $i = $i + 2
            } else {
                $i = $length
            }
            continue
        }

        [void]$builder.Append($character)
        $i = $i + 1
    }

    $withoutComments = $builder.ToString()

    $commaBuilder = New-Object System.Text.StringBuilder
    $inString = $false
    $escaped = $false
    $length = $withoutComments.Length
    $j = 0

    while ($j -lt $length) {
        $character = $withoutComments[$j]

        if ($inString) {
            [void]$commaBuilder.Append($character)
            if ($escaped) {
                $escaped = $false
            } elseif ($character -eq [char]'\') {
                $escaped = $true
            } elseif ($character -eq [char]'"') {
                $inString = $false
            }
            $j = $j + 1
            continue
        }

        if ($character -eq [char]'"') {
            $inString = $true
            [void]$commaBuilder.Append($character)
            $j = $j + 1
            continue
        }

        if ($character -eq [char]',') {
            $lookahead = $j + 1
            while (($lookahead -lt $length) -and [char]::IsWhiteSpace($withoutComments[$lookahead])) {
                $lookahead = $lookahead + 1
            }
            if (($lookahead -lt $length) -and (($withoutComments[$lookahead] -eq [char]'}') -or ($withoutComments[$lookahead] -eq [char]']'))) {
                $j = $j + 1
                continue
            }
        }

        [void]$commaBuilder.Append($character)
        $j = $j + 1
    }

    return $commaBuilder.ToString()
}

# ---------------------------------------------------------------------------
# Step A - Antigravity global manifests
# ---------------------------------------------------------------------------
$geminiConfigDir = Join-Path $env:USERPROFILE '.gemini\config'
$skillsJsonPath = Join-Path $geminiConfigDir 'skills.json'
$rulesJsonPath = Join-Path $geminiConfigDir 'rules.json'

$skillsObject = [PSCustomObject]@{
    entries = @(
        [PSCustomObject]@{ path = "$RepoRootSlash/.agents/skills" }
    )
}
$rulesObject = [PSCustomObject]@{
    entries = @(
        [PSCustomObject]@{ path = "$RepoRootSlash/.agents/rules/common" },
        [PSCustomObject]@{ path = "$RepoRootSlash/.agents/rules/commander" }
    )
}

$skillsText = ($skillsObject | ConvertTo-Json -Depth 10) + "`r`n"
$rulesText = ($rulesObject | ConvertTo-Json -Depth 10) + "`r`n"

$geminiConfigExists = Test-Path -LiteralPath $geminiConfigDir -PathType Container
if (-not $geminiConfigExists) {
    if ($CheckOnly) {
        $results += New-Result -Component 'Antigravity skills.json' -Target $skillsJsonPath -Status '[PENDING]' -Detail 'Config directory missing'
        $results += New-Result -Component 'Antigravity rules.json' -Target $rulesJsonPath -Status '[PENDING]' -Detail 'Config directory missing'
    } else {
        try {
            New-Item -ItemType Directory -Path $geminiConfigDir -Force | Out-Null
            $geminiConfigExists = $true
        } catch {
            $results += New-Result -Component 'Antigravity config' -Target $geminiConfigDir -Status '[ERROR]' -Detail ("Failed to create directory: " + $_.Exception.Message)
        }
    }
}

if ($geminiConfigExists) {
    $results += Sync-JsonFile -Component 'Antigravity skills.json' -Path $skillsJsonPath -DesiredText $skillsText -CheckOnly:$CheckOnly
    $results += Sync-JsonFile -Component 'Antigravity rules.json' -Path $rulesJsonPath -DesiredText $rulesText -CheckOnly:$CheckOnly
}

# ---------------------------------------------------------------------------
# Step B - Cross-editor directory junctions
# ---------------------------------------------------------------------------
$skillsTargetPath = Join-Path $RepoRoot '.agents\skills'
$skillsTargetNormalized = Get-NormalizedPath -Path $skillsTargetPath

$linkSpecs = @(
    [PSCustomObject]@{
        Component = 'Generic agents skill link'
        Path      = (Join-Path $env:USERPROFILE '.agents\skills')
    }
)
if (-not $SkipClaude) {
    $linkSpecs += [PSCustomObject]@{
        Component = 'Claude skill link'
        Path      = (Join-Path $env:USERPROFILE '.claude\skills')
    }
}

foreach ($linkSpec in $linkSpecs) {
    $results += Sync-Link -Component $linkSpec.Component -LinkPath $linkSpec.Path -TargetPath $skillsTargetPath -ExpectedTarget $skillsTargetNormalized -CheckOnly:$CheckOnly
}

# ---------------------------------------------------------------------------
# Step C - OpenCode global opencode.jsonc instructions
# ---------------------------------------------------------------------------
$commonRulesDir = Join-Path $RepoRoot '.agents\rules\common'
$commonRuleFiles = @()
if (Test-Path -LiteralPath $commonRulesDir -PathType Container) {
    $commonRuleFiles = @(Get-ChildItem -LiteralPath $commonRulesDir -Filter '*.md' -File | Sort-Object Name)
}

$commonRulePaths = @()
foreach ($ruleFile in $commonRuleFiles) {
    $commonRulePaths += ($ruleFile.FullName -replace '\\', '/')
}

$opencodePath = Join-Path $env:USERPROFILE '.config\opencode\opencode.jsonc'
$opencodeExists = Test-Path -LiteralPath $opencodePath -PathType Leaf
$rawOpencodeText = ''
$opencodeObject = $null
$parseError = ''

if ($opencodeExists) {
    try {
        $rawOpencodeText = [System.IO.File]::ReadAllText($opencodePath, [System.Text.Encoding]::UTF8)
        $cleanOpencodeText = Remove-JsoncExtras -Text $rawOpencodeText
        $opencodeObject = $cleanOpencodeText | ConvertFrom-Json
    } catch {
        $parseError = $_.Exception.Message
    }
} else {
    $opencodeObject = [PSCustomObject]@{ '$schema' = 'https://opencode.ai/config.json' }
}

$newOpencodeText = $null

if ($parseError -ne '') {
    $results += New-Result -Component 'OpenCode instructions' -Target $opencodePath -Status '[ERROR]' -Detail ("Cannot parse existing JSONC: " + $parseError)
} else {
    try {
        $existingInstructions = @()
        $instructionsProperty = $opencodeObject.PSObject.Properties['instructions']
        if ($null -ne $instructionsProperty) {
            if ($null -ne $opencodeObject.instructions) {
                $existingInstructions = @($opencodeObject.instructions)
            }
        }

        $rulesPrefix = $RepoRootSlash + '/.agents/rules/'
        $finalInstructions = New-Object System.Collections.Generic.List[string]

        foreach ($entry in $existingInstructions) {
            if ($null -eq $entry) {
                continue
            }
            $entryText = [string]$entry
            $entryNormalized = $entryText -replace '\\', '/'
            if ($entryNormalized.StartsWith($rulesPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
                continue
            }
            if (-not $finalInstructions.Contains($entryText)) {
                $finalInstructions.Add($entryText)
            }
        }

        foreach ($rulePath in $commonRulePaths) {
            if (-not $finalInstructions.Contains($rulePath)) {
                $finalInstructions.Add($rulePath)
            }
        }

        $opencodeObject | Add-Member -Force -NotePropertyName 'instructions' -NotePropertyValue ($finalInstructions.ToArray())
        $newOpencodeText = ($opencodeObject | ConvertTo-Json -Depth 20) + "`r`n"
        $null = $newOpencodeText | ConvertFrom-Json
    } catch {
        $results += New-Result -Component 'OpenCode instructions' -Target $opencodePath -Status '[ERROR]' -Detail ("Failed to build JSON: " + $_.Exception.Message)
        $newOpencodeText = $null
    }
}

if ($null -ne $newOpencodeText) {
    $unchanged = $false
    if ($opencodeExists) {
        try {
            $existingObject = (Remove-JsoncExtras -Text $rawOpencodeText) | ConvertFrom-Json
            $existingCompressed = $existingObject | ConvertTo-Json -Depth 20 -Compress
            $newCompressed = $opencodeObject | ConvertTo-Json -Depth 20 -Compress
            if ($existingCompressed -eq $newCompressed) {
                $unchanged = $true
            }
        } catch {
            $unchanged = $false
        }
    }

    if (-not $opencodeExists) {
        if ($CheckOnly) {
            $results += New-Result -Component 'OpenCode instructions' -Target $opencodePath -Status '[PENDING]' -Detail 'File missing'
        } else {
            try {
                $opencodeParent = Split-Path -Parent $opencodePath
                if (-not (Test-Path -LiteralPath $opencodeParent -PathType Container)) {
                    New-Item -ItemType Directory -Path $opencodeParent -Force | Out-Null
                }
                Write-Utf8NoBom -Path $opencodePath -Text $newOpencodeText
                $results += New-Result -Component 'OpenCode instructions' -Target $opencodePath -Status '[UPDATED]' -Detail 'Created with rules/common instructions'
            } catch {
                $results += New-Result -Component 'OpenCode instructions' -Target $opencodePath -Status '[ERROR]' -Detail ("Failed to write file: " + $_.Exception.Message)
            }
        }
    } elseif ($unchanged) {
        $results += New-Result -Component 'OpenCode instructions' -Target $opencodePath -Status '[OK]' -Detail 'instructions already current'
    } elseif ($CheckOnly) {
        $results += New-Result -Component 'OpenCode instructions' -Target $opencodePath -Status '[PENDING]' -Detail 'instructions need update'
    } else {
        try {
            Copy-Item -LiteralPath $opencodePath -Destination ($opencodePath + '.bak') -Force
            Write-Utf8NoBom -Path $opencodePath -Text $newOpencodeText
            $results += New-Result -Component 'OpenCode instructions' -Target $opencodePath -Status '[UPDATED]' -Detail 'Updated rules/common instructions (backup written)'
        } catch {
            $results += New-Result -Component 'OpenCode instructions' -Target $opencodePath -Status '[ERROR]' -Detail ("Failed to update file: " + $_.Exception.Message)
        }
    }
}

# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------
$modeLabel = 'apply'
if ($CheckOnly) {
    $modeLabel = 'check-only'
}

Write-Host ""
Write-Host ("Sync summary ({0})" -f $modeLabel)
$results | Format-Table -AutoSize Component, Target, Status, Detail | Out-String -Width 4096 | Write-Host

$errorCount = @($results | Where-Object { $_.Status -eq '[ERROR]' }).Count
if ($errorCount -gt 0) {
    exit 1
}
exit 0
