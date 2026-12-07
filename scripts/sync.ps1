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
    Write-Host "  ~/.gemini/config/hooks.json"
    Write-Host "  ~/.agents/skills            (junction)"
    Write-Host "  ~/.claude/skills            (junction, unless -SkipClaude)"
    Write-Host "  ~/.config/opencode/opencode.jsonc"
    exit 0
}

. (Join-Path $PSScriptRoot '_common.ps1')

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

function Sync-JsonFile {
    param(
        [string]$Component,
        [string]$Path,
        [string]$DesiredText,
        [switch]$CheckOnly
    )
    $exists = Test-Path -LiteralPath $Path -PathType Leaf
    if ($exists) {
        $existingText = Read-Utf8Text -Path $Path
        $equivalent = Test-JsonEquivalent -ExistingText $existingText -DesiredText $DesiredText
        $hasBom = Test-HasBom -Path $Path
        if ($equivalent -and (-not $hasBom)) {
            return New-Result -Component $Component -Target $Path -Status '[OK]' -Detail 'Content matches'
        }
        if ($CheckOnly) {
            $detail = 'Content differs'
            if ($hasBom) {
                $detail = 'Unexpected BOM'
            }
            return New-Result -Component $Component -Target $Path -Status '[PENDING]' -Detail $detail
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
# Step A2 - Antigravity SessionStart hook (hooks.json)
# ---------------------------------------------------------------------------
$hooksJsonPath = Join-Path $geminiConfigDir 'hooks.json'
$hookCommand = 'node "' + $RepoRootSlash + '/.agents/hooks/session-start.mjs"'
$desiredHookEntry = [PSCustomObject]@{
    SessionStart = @(
        [PSCustomObject]@{
            type    = 'command'
            command = $hookCommand
            timeout = 5
        }
    )
}

$hooksExists = Test-Path -LiteralPath $hooksJsonPath -PathType Leaf
$hooksObject = $null
$existingHooksCompressed = ''
$hooksParseError = ''

if ($hooksExists) {
    try {
        $hooksObject = (Read-Utf8Text -Path $hooksJsonPath) | ConvertFrom-Json
        if ($null -eq $hooksObject) {
            $hooksObject = [PSCustomObject]@{}
        }
        $existingHooksCompressed = ($hooksObject | ConvertTo-Json -Depth 20 -Compress)
    } catch {
        $hooksParseError = $_.Exception.Message
    }
} else {
    $hooksObject = [PSCustomObject]@{}
}

if ($hooksParseError -ne '') {
    $results += New-Result -Component 'Antigravity hooks.json' -Target $hooksJsonPath -Status '[ERROR]' -Detail ("Cannot parse existing JSON: " + $hooksParseError)
} else {
    try {
        $hooksObject | Add-Member -Force -NotePropertyName 'agentcontrol-session-start' -NotePropertyValue $desiredHookEntry
        $newHooksText = ($hooksObject | ConvertTo-Json -Depth 20) + "`r`n"
        $null = $newHooksText | ConvertFrom-Json

        $hooksUnchanged = $false
        if ($hooksExists -and ($existingHooksCompressed -ne '')) {
            $newHooksCompressed = $hooksObject | ConvertTo-Json -Depth 20 -Compress
            if (($existingHooksCompressed -eq $newHooksCompressed) -and (-not (Test-HasBom -Path $hooksJsonPath))) {
                $hooksUnchanged = $true
            }
        }

        if (-not $hooksExists) {
            if ($CheckOnly) {
                $results += New-Result -Component 'Antigravity hooks.json' -Target $hooksJsonPath -Status '[PENDING]' -Detail 'File missing'
            } else {
                if (-not (Test-Path -LiteralPath $geminiConfigDir -PathType Container)) {
                    New-Item -ItemType Directory -Path $geminiConfigDir -Force | Out-Null
                }
                Write-Utf8NoBom -Path $hooksJsonPath -Text $newHooksText
                $results += New-Result -Component 'Antigravity hooks.json' -Target $hooksJsonPath -Status '[UPDATED]' -Detail 'Created with SessionStart hook'
            }
        } elseif ($hooksUnchanged) {
            $results += New-Result -Component 'Antigravity hooks.json' -Target $hooksJsonPath -Status '[OK]' -Detail 'SessionStart hook already current'
        } elseif ($CheckOnly) {
            $hooksDetail = 'SessionStart hook needs update'
            if (Test-HasBom -Path $hooksJsonPath) {
                $hooksDetail = 'Unexpected BOM'
            }
            $results += New-Result -Component 'Antigravity hooks.json' -Target $hooksJsonPath -Status '[PENDING]' -Detail $hooksDetail
        } else {
            Copy-Item -LiteralPath $hooksJsonPath -Destination ($hooksJsonPath + '.bak') -Force
            Write-Utf8NoBom -Path $hooksJsonPath -Text $newHooksText
            $results += New-Result -Component 'Antigravity hooks.json' -Target $hooksJsonPath -Status '[UPDATED]' -Detail 'Upserted SessionStart hook (backup written)'
        }
    } catch {
        $results += New-Result -Component 'Antigravity hooks.json' -Target $hooksJsonPath -Status '[ERROR]' -Detail ("Failed to update hooks.json: " + $_.Exception.Message)
    }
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
$existingCompressed = ''
$parseError = ''

if ($opencodeExists) {
    try {
        $rawOpencodeText = Read-Utf8Text -Path $opencodePath
        $cleanOpencodeText = Remove-JsoncExtras -Text $rawOpencodeText
        $opencodeObject = $cleanOpencodeText | ConvertFrom-Json
        $existingCompressed = ($opencodeObject | ConvertTo-Json -Depth 20 -Compress)
    } catch {
        $parseError = $_.Exception.Message
    }
} else {
    $opencodeObject = [PSCustomObject]@{ '$schema' = 'https://opencode.ai/config.json' }
}

$opencodeDefaultsPath = Join-Path $RepoRoot '.agents\opencode.defaults.json'
$opencodeDefaults = $null
$defaultsError = ''

if (-not (Test-Path -LiteralPath $opencodeDefaultsPath -PathType Leaf)) {
    $defaultsError = 'File missing'
} else {
    try {
        $opencodeDefaults = (Read-Utf8Text -Path $opencodeDefaultsPath) | ConvertFrom-Json
    } catch {
        $defaultsError = 'Invalid JSON: ' + $_.Exception.Message
    }
}
if (($defaultsError -eq '') -and ($null -eq $opencodeDefaults)) {
    $defaultsError = 'Empty JSON document'
}
if ($defaultsError -ne '') {
    $results += New-Result -Component 'OpenCode defaults' -Target $opencodeDefaultsPath -Status '[ERROR]' -Detail $defaultsError
}

$newOpencodeText = $null

if ($parseError -ne '') {
    $results += New-Result -Component 'OpenCode instructions' -Target $opencodePath -Status '[ERROR]' -Detail ("Cannot parse existing JSONC: " + $parseError)
} elseif ($defaultsError -eq '') {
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

        # Merge repository defaults (model, formatter, tool_output, agents, policies)
        $opencodeObject | Add-Member -Force -NotePropertyName 'model' -NotePropertyValue $opencodeDefaults.model
        $opencodeObject | Add-Member -Force -NotePropertyName 'formatter' -NotePropertyValue $opencodeDefaults.formatter
        $opencodeObject | Add-Member -Force -NotePropertyName 'tool_output' -NotePropertyValue $opencodeDefaults.tool_output

        $agentsObj = $null
        $agentsProperty = $opencodeObject.PSObject.Properties['agents']
        if (($null -ne $agentsProperty) -and ($null -ne $agentsProperty.Value)) {
            $agentsObj = $agentsProperty.Value
        } else {
            $agentsObj = [PSCustomObject]@{}
        }
        $defaultAgentsProperty = $opencodeDefaults.PSObject.Properties['agents']
        if (($null -ne $defaultAgentsProperty) -and ($null -ne $defaultAgentsProperty.Value)) {
            foreach ($agentProperty in $defaultAgentsProperty.Value.PSObject.Properties) {
                $agentsObj | Add-Member -Force -NotePropertyName $agentProperty.Name -NotePropertyValue $agentProperty.Value
            }
        }
        $opencodeObject | Add-Member -Force -NotePropertyName 'agents' -NotePropertyValue $agentsObj

        $mergedPolicies = New-Object System.Collections.Generic.List[object]
        $policiesProperty = $opencodeObject.PSObject.Properties['policies']
        if (($null -ne $policiesProperty) -and ($null -ne $policiesProperty.Value)) {
            foreach ($existingPolicy in @($policiesProperty.Value)) {
                if ($null -ne $existingPolicy) {
                    $mergedPolicies.Add($existingPolicy)
                }
            }
        }
        $defaultPoliciesProperty = $opencodeDefaults.PSObject.Properties['policies']
        if (($null -ne $defaultPoliciesProperty) -and ($null -ne $defaultPoliciesProperty.Value)) {
            foreach ($defaultPolicy in @($defaultPoliciesProperty.Value)) {
                if ($null -eq $defaultPolicy) {
                    continue
                }
                $isDuplicate = $false
                foreach ($mergedPolicy in $mergedPolicies) {
                    $sameAction = ([string]$mergedPolicy.action -eq [string]$defaultPolicy.action)
                    $sameResource = ([string]$mergedPolicy.resource -eq [string]$defaultPolicy.resource)
                    $sameEffect = ([string]$mergedPolicy.effect -eq [string]$defaultPolicy.effect)
                    if ($sameAction -and $sameResource -and $sameEffect) {
                        $isDuplicate = $true
                        break
                    }
                }
                if (-not $isDuplicate) {
                    $mergedPolicies.Add($defaultPolicy)
                }
            }
        }
        $opencodeObject | Add-Member -Force -NotePropertyName 'policies' -NotePropertyValue ($mergedPolicies.ToArray())

        $newOpencodeText = ($opencodeObject | ConvertTo-Json -Depth 20) + "`r`n"
        $null = $newOpencodeText | ConvertFrom-Json
    } catch {
        $results += New-Result -Component 'OpenCode instructions' -Target $opencodePath -Status '[ERROR]' -Detail ("Failed to build JSON: " + $_.Exception.Message)
        $newOpencodeText = $null
    }
}

if ($null -ne $newOpencodeText) {
    $unchanged = $false
    if ($opencodeExists -and ($existingCompressed -ne '')) {
        $newCompressed = $opencodeObject | ConvertTo-Json -Depth 20 -Compress
        if (($existingCompressed -eq $newCompressed) -and (-not (Test-HasBom -Path $opencodePath))) {
            $unchanged = $true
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
                $results += New-Result -Component 'OpenCode instructions' -Target $opencodePath -Status '[UPDATED]' -Detail 'Created with defaults and rules/common instructions'
            } catch {
                $results += New-Result -Component 'OpenCode instructions' -Target $opencodePath -Status '[ERROR]' -Detail ("Failed to write file: " + $_.Exception.Message)
            }
        }
    } elseif ($unchanged) {
        $results += New-Result -Component 'OpenCode instructions' -Target $opencodePath -Status '[OK]' -Detail 'defaults/instructions already current'
    } elseif ($CheckOnly) {
        $results += New-Result -Component 'OpenCode instructions' -Target $opencodePath -Status '[PENDING]' -Detail 'defaults/instructions need update'
    } else {
        try {
            Copy-Item -LiteralPath $opencodePath -Destination ($opencodePath + '.bak') -Force
            Write-Utf8NoBom -Path $opencodePath -Text $newOpencodeText
            $results += New-Result -Component 'OpenCode instructions' -Target $opencodePath -Status '[UPDATED]' -Detail 'Updated defaults and rules/common instructions (backup written)'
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
