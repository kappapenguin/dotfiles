[CmdletBinding()]
param(
    [switch]$SkipGlobalCheck,
    [switch]$Help
)

if ($Help) {
    Write-Host "validate.ps1 - validate rules, skills, manifests, encoding, and global wiring"
    Write-Host ""
    Write-Host "Usage:"
    Write-Host "  .\scripts\validate.ps1                  Run all checks (including global sync)"
    Write-Host "  .\scripts\validate.ps1 -SkipGlobalCheck Run repository-local checks only"
    Write-Host "  .\scripts\validate.ps1 -Help            Show this help"
    Write-Host ""
    Write-Host "Exit codes: 0 = all checks passed, 1 = one or more checks failed"
    exit 0
}

. (Join-Path $PSScriptRoot '_common.ps1')

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRootSlash = $RepoRoot -replace '\\', '/'

$script:PassCount = 0
$script:FailCount = 0

function Add-Pass {
    param([string]$Message)
    Write-Host ("[PASS] " + $Message)
    $script:PassCount = $script:PassCount + 1
}

function Add-Fail {
    param([string]$Message)
    Write-Host ("[FAIL] " + $Message)
    $script:FailCount = $script:FailCount + 1
}

function Get-Frontmatter {
    param([string]$Text)
    if ($Text -match '(?s)\A---\s*\r?\n(.*?)\r?\n---\s*(\r?\n|$)') {
        return $Matches[1]
    }
    return $null
}

function Get-FrontmatterValue {
    param(
        [string]$Frontmatter,
        [string]$Key
    )
    $pattern = '(?m)^' + [regex]::Escape($Key) + ':[ \t]*(.*)$'
    if ($Frontmatter -match $pattern) {
        $value = $Matches[1].Trim()
        if ($value.Length -ge 2) {
            $first = $value.Substring(0, 1)
            $last = $value.Substring($value.Length - 1, 1)
            if ((($first -eq '"') -and ($last -eq '"')) -or (($first -eq "'") -and ($last -eq "'"))) {
                $value = $value.Substring(1, $value.Length - 2)
            }
        }
        return $value
    }
    return $null
}

# ---------------------------------------------------------------------------
# 1. Skills
# ---------------------------------------------------------------------------
Write-Host ""
Write-Host "== Skills =="
$skillsDir = Join-Path $RepoRoot '.agents\skills'

if (-not (Test-Path -LiteralPath $skillsDir -PathType Container)) {
    Add-Fail "Skills directory is missing: .agents/skills"
} else {
    $skillDirectories = @(Get-ChildItem -LiteralPath $skillsDir -Directory | Sort-Object Name)
    if ($skillDirectories.Count -eq 0) {
        Add-Fail "No skill directories found under .agents/skills"
    }

    foreach ($skillDirectory in $skillDirectories) {
        $skillName = $skillDirectory.Name
        $skillFile = Join-Path $skillDirectory.FullName 'SKILL.md'
        $failuresBefore = $script:FailCount

        if (-not (Test-Path -LiteralPath $skillFile -PathType Leaf)) {
            Add-Fail ("Skill '{0}': SKILL.md is missing" -f $skillName)
            continue
        }

        if (Test-HasBom -Path $skillFile) {
            Add-Fail ("Skill '{0}': SKILL.md must be UTF-8 without BOM" -f $skillName)
        }

        $skillText = Read-Utf8Text -Path $skillFile
        $frontmatter = Get-Frontmatter -Text $skillText
        if ($null -eq $frontmatter) {
            Add-Fail ("Skill '{0}': missing YAML frontmatter" -f $skillName)
            continue
        }

        $declaredName = Get-FrontmatterValue -Frontmatter $frontmatter -Key 'name'
        if ([string]::IsNullOrWhiteSpace($declaredName)) {
            Add-Fail ("Skill '{0}': frontmatter 'name' is empty" -f $skillName)
        } else {
            if ($declaredName -ne $skillName) {
                Add-Fail ("Skill '{0}': frontmatter name '{1}' does not match folder" -f $skillName, $declaredName)
            }
            if ($declaredName -notmatch '^[a-z0-9]+(-[a-z0-9]+)*$') {
                Add-Fail ("Skill '{0}': name must match ^[a-z0-9]+(-[a-z0-9]+)*$" -f $skillName)
            }
            if ($declaredName.Length -gt 64) {
                Add-Fail ("Skill '{0}': name exceeds 64 characters" -f $skillName)
            }
        }

        $description = Get-FrontmatterValue -Frontmatter $frontmatter -Key 'description'
        if ([string]::IsNullOrWhiteSpace($description)) {
            Add-Fail ("Skill '{0}': frontmatter 'description' is empty" -f $skillName)
        } elseif ($description.Length -gt 1024) {
            Add-Fail ("Skill '{0}': description exceeds 1,024 characters" -f $skillName)
        }

        $byteLength = (Get-Item -LiteralPath $skillFile).Length
        if ($byteLength -gt 24000) {
            Add-Fail ("Skill '{0}': SKILL.md exceeds 24,000 bytes ({1})" -f $skillName, $byteLength)
        }

        $lineCount = [System.IO.File]::ReadAllLines($skillFile, [System.Text.Encoding]::UTF8).Length
        if ($lineCount -gt 500) {
            Add-Fail ("Skill '{0}': SKILL.md exceeds 500 lines ({1})" -f $skillName, $lineCount)
        }

        $linkMatches = [regex]::Matches($skillText, '\[[^\]]*\]\(([^)]+)\)')
        foreach ($linkMatch in $linkMatches) {
            $linkTarget = $linkMatch.Groups[1].Value.Trim()
            if ($linkTarget.StartsWith('<')) {
                $closeIndex = $linkTarget.IndexOf('>')
                if ($closeIndex -gt 0) {
                    $linkTarget = $linkTarget.Substring(1, $closeIndex - 1)
                }
            }
            $linkTarget = ($linkTarget -split '\s+')[0]
            if ($linkTarget -match '^(https?://|#|mailto:)') {
                continue
            }
            $linkTarget = $linkTarget -replace '#.*$', ''
            if ([string]::IsNullOrWhiteSpace($linkTarget)) {
                continue
            }
            if ([System.IO.Path]::IsPathRooted($linkTarget)) {
                continue
            }
            $decodedTarget = [System.Uri]::UnescapeDataString($linkTarget)
            $resolvedTarget = Join-Path $skillDirectory.FullName $decodedTarget
            if (-not (Test-Path -LiteralPath $resolvedTarget)) {
                Add-Fail ("Skill '{0}': broken link '{1}'" -f $skillName, $linkTarget)
            }
        }

        if ($script:FailCount -eq $failuresBefore) {
            Add-Pass ("Skill '{0}' is valid" -f $skillName)
        }
    }
}

# ---------------------------------------------------------------------------
# 2. Rules
# ---------------------------------------------------------------------------
Write-Host ""
Write-Host "== Rules =="
$validTriggers = @('always_on', 'glob', 'model_decision', 'manual')
$commonRulesDirectory = Join-Path $RepoRoot '.agents\rules\common'
$ruleDirectories = @(
    $commonRulesDirectory,
    (Join-Path $RepoRoot '.agents\rules\commander')
)

foreach ($ruleDirectory in $ruleDirectories) {
    $relativeRuleDirectory = $ruleDirectory.Substring($RepoRoot.Length).TrimStart('\', '/')
    if (-not (Test-Path -LiteralPath $ruleDirectory -PathType Container)) {
        Add-Fail ("Rule directory is missing: {0}" -f $relativeRuleDirectory)
        continue
    }

    $isCommonDirectory = ((Get-NormalizedPath -Path $ruleDirectory) -eq (Get-NormalizedPath -Path $commonRulesDirectory))

    $ruleFiles = @(Get-ChildItem -LiteralPath $ruleDirectory -Filter '*.md' -File | Sort-Object Name)
    if ($ruleFiles.Count -eq 0) {
        Add-Fail ("No rule files found in {0}" -f $relativeRuleDirectory)
    }

    foreach ($ruleFile in $ruleFiles) {
        $failuresBefore = $script:FailCount
        $relativeRuleFile = $ruleFile.FullName.Substring($RepoRoot.Length).TrimStart('\', '/')

        if (Test-HasBom -Path $ruleFile.FullName) {
            Add-Fail ("Rule '{0}': must be UTF-8 without BOM" -f $relativeRuleFile)
        }

        $ruleText = Read-Utf8Text -Path $ruleFile.FullName
        $frontmatter = Get-Frontmatter -Text $ruleText
        if ($null -eq $frontmatter) {
            Add-Fail ("Rule '{0}': missing YAML frontmatter" -f $relativeRuleFile)
        } else {
            $trigger = Get-FrontmatterValue -Frontmatter $frontmatter -Key 'trigger'
            if ([string]::IsNullOrWhiteSpace($trigger)) {
                Add-Fail ("Rule '{0}': frontmatter 'trigger' is missing" -f $relativeRuleFile)
            } elseif ($validTriggers -notcontains $trigger) {
                Add-Fail ("Rule '{0}': trigger '{1}' is not one of {2}" -f $relativeRuleFile, $trigger, ($validTriggers -join ', '))
            }
        }

        if ($isCommonDirectory) {
            if ($ruleText -match '(delegate_task|opencode-delegation|providerInstanceId)') {
                Add-Fail ("Common rule '{0}' must not contain commander/delegation terms" -f $relativeRuleFile)
            }
        }

        if ($ruleFile.Length -gt 24000) {
            Add-Fail ("Rule '{0}': exceeds 24,000 bytes ({1})" -f $relativeRuleFile, $ruleFile.Length)
        }

        if ($script:FailCount -eq $failuresBefore) {
            Add-Pass ("Rule '{0}' is valid" -f $relativeRuleFile)
        }
    }
}

# ---------------------------------------------------------------------------
# 3. Local manifest
# ---------------------------------------------------------------------------
Write-Host ""
Write-Host "== Local manifest =="
$manifestPath = Join-Path $RepoRoot '.agents\rules.json'
$manifestFailuresBefore = $script:FailCount

if (-not (Test-Path -LiteralPath $manifestPath -PathType Leaf)) {
    Add-Fail "Local manifest is missing: .agents/rules.json"
} else {
    if (Test-HasBom -Path $manifestPath) {
        Add-Fail ".agents/rules.json must be UTF-8 without BOM"
    }

    try {
        $manifestText = Read-Utf8Text -Path $manifestPath
        $manifest = $manifestText | ConvertFrom-Json
        $entries = @()
        if ($null -ne $manifest.entries) {
            $entries = @($manifest.entries)
        }
        if ($entries.Count -eq 0) {
            Add-Fail ".agents/rules.json has no entries"
        }

        foreach ($entry in $entries) {
            if ($null -eq $entry -or [string]::IsNullOrWhiteSpace([string]$entry.path)) {
                Add-Fail ".agents/rules.json contains an entry without a path"
                continue
            }
            $entryPath = [string]$entry.path
            if ([System.IO.Path]::IsPathRooted($entryPath)) {
                $absoluteEntry = [System.IO.Path]::GetFullPath($entryPath)
            } else {
                $absoluteEntry = [System.IO.Path]::GetFullPath((Join-Path $RepoRoot $entryPath))
            }
            $rootFull = [System.IO.Path]::GetFullPath($RepoRoot).TrimEnd([char]'\', [char]'/')
            if (-not $absoluteEntry.StartsWith($rootFull, [System.StringComparison]::OrdinalIgnoreCase)) {
                Add-Fail (".agents/rules.json entry is outside the repository: {0}" -f $entryPath)
            } elseif (-not (Test-Path -LiteralPath $absoluteEntry)) {
                Add-Fail (".agents/rules.json entry does not exist: {0}" -f $entryPath)
            }
        }
    } catch {
        Add-Fail (".agents/rules.json is not valid JSON: {0}" -f $_.Exception.Message)
    }
}

if ($script:FailCount -eq $manifestFailuresBefore) {
    Add-Pass ".agents/rules.json is valid"
}

# ---------------------------------------------------------------------------
# 3.5 Local OpenCode defaults and SessionStart hook
# ---------------------------------------------------------------------------
Write-Host ""
Write-Host "== Local defaults and hooks =="
$defaultsFailuresBefore = $script:FailCount
$localDefaultsPath = Join-Path $RepoRoot '.agents\opencode.defaults.json'

if (-not (Test-Path -LiteralPath $localDefaultsPath -PathType Leaf)) {
    Add-Fail "Local defaults are missing: .agents/opencode.defaults.json"
} else {
    if (Test-HasBom -Path $localDefaultsPath) {
        Add-Fail ".agents/opencode.defaults.json must be UTF-8 without BOM"
    }
    try {
        $localDefaults = (Read-Utf8Text -Path $localDefaultsPath) | ConvertFrom-Json
        if ($null -eq $localDefaults.PSObject.Properties['model']) {
            Add-Fail ".agents/opencode.defaults.json has no 'model'"
        }
        if ($null -eq $localDefaults.PSObject.Properties['formatter']) {
            Add-Fail ".agents/opencode.defaults.json has no 'formatter'"
        }
        if ($null -eq $localDefaults.PSObject.Properties['tool_output']) {
            Add-Fail ".agents/opencode.defaults.json has no 'tool_output'"
        }
        $defaultAgentsProperty = $localDefaults.PSObject.Properties['agents']
        if (($null -eq $defaultAgentsProperty) -or ($null -eq $defaultAgentsProperty.Value)) {
            Add-Fail ".agents/opencode.defaults.json has no 'agents'"
        } else {
            $titleAgentProperty = $defaultAgentsProperty.Value.PSObject.Properties['title']
            if (($null -eq $titleAgentProperty) -or ($null -eq $titleAgentProperty.Value) -or ($null -eq $titleAgentProperty.Value.PSObject.Properties['model'])) {
                Add-Fail ".agents/opencode.defaults.json has no 'agents.title.model'"
            }
        }
        if ($null -eq $localDefaults.PSObject.Properties['policies']) {
            Add-Fail ".agents/opencode.defaults.json has no 'policies'"
        }
    } catch {
        Add-Fail (".agents/opencode.defaults.json is not valid JSON: {0}" -f $_.Exception.Message)
    }
}

$hookScriptPath = Join-Path $RepoRoot '.agents\hooks\session-start.mjs'
if (-not (Test-Path -LiteralPath $hookScriptPath -PathType Leaf)) {
    Add-Fail "SessionStart hook is missing: .agents/hooks/session-start.mjs"
} else {
    if (Test-HasBom -Path $hookScriptPath) {
        Add-Fail ".agents/hooks/session-start.mjs must be UTF-8 without BOM"
    }
    $nodeCommand = Get-Command node -ErrorAction SilentlyContinue
    if ($null -ne $nodeCommand) {
        & $nodeCommand.Source --check $hookScriptPath
        if ($LASTEXITCODE -ne 0) {
            Add-Fail ".agents/hooks/session-start.mjs failed 'node --check'"
        }
    }
}

if ($script:FailCount -eq $defaultsFailuresBefore) {
    Add-Pass "Local defaults and SessionStart hook are valid"
}

# ---------------------------------------------------------------------------
# 4. Portability
# ---------------------------------------------------------------------------
Write-Host ""
Write-Host "== Portability =="
$portabilityFailuresBefore = $script:FailCount
$currentUser = [Environment]::UserName
$escapedUser = [regex]::Escape($currentUser)
$userPathPattern = '([A-Za-z]:[\\/]+Users[\\/]+' + $escapedUser + ')'
$userPathRegex = New-Object System.Text.RegularExpressions.Regex($userPathPattern, [System.Text.RegularExpressions.RegexOptions]::IgnoreCase)

$allFiles = @(Get-ChildItem -LiteralPath $RepoRoot -Recurse -File -Force | Where-Object {
    ($_.FullName -notmatch '[\\/]\.git([\\/]|$)') -and ($_.Name -notlike '*.bak')
})

foreach ($file in $allFiles) {
    $relativeFile = $file.FullName.Substring($RepoRoot.Length).TrimStart('\', '/')
    try {
        $fileText = Read-Utf8Text -Path $file.FullName
    } catch {
        Add-Fail ("Could not read file for portability check: {0}" -f $relativeFile)
        continue
    }
    if ($userPathRegex.IsMatch($fileText)) {
        Add-Fail ("Hardcoded machine path for the current user found in {0}" -f $relativeFile)
    }
}

if ($script:FailCount -eq $portabilityFailuresBefore) {
    Add-Pass ("No hardcoded user paths in {0} files" -f $allFiles.Count)
}

# ---------------------------------------------------------------------------
# 5. PowerShell scripts
# ---------------------------------------------------------------------------
Write-Host ""
Write-Host "== PowerShell scripts =="
$powerShellFiles = @(Get-ChildItem -LiteralPath $RepoRoot -Recurse -File -Filter '*.ps1' -Force | Sort-Object FullName)
if ($powerShellFiles.Count -eq 0) {
    Add-Fail "No PowerShell scripts found"
}

foreach ($powerShellFile in $powerShellFiles) {
    $failuresBefore = $script:FailCount
    $relativeScript = $powerShellFile.FullName.Substring($RepoRoot.Length).TrimStart('\', '/')

    if (-not (Test-HasBom -Path $powerShellFile.FullName)) {
        Add-Fail ("{0}: must be UTF-8 with BOM" -f $relativeScript)
    }

    $tokens = $null
    $parseErrors = $null
    $null = [System.Management.Automation.Language.Parser]::ParseFile($powerShellFile.FullName, [ref]$tokens, [ref]$parseErrors)
    $parseErrorCount = @($parseErrors).Count
    if ($parseErrorCount -gt 0) {
        foreach ($parseError in @($parseErrors)) {
            Add-Fail ("{0}: parse error: {1}" -f $relativeScript, $parseError.Message)
        }
    }

    if ($script:FailCount -eq $failuresBefore) {
        Add-Pass ("{0} has BOM and parses cleanly" -f $relativeScript)
    }
}

# ---------------------------------------------------------------------------
# 6. No-BOM for markdown / JSON / MJS / .gitignore
# ---------------------------------------------------------------------------
Write-Host ""
Write-Host "== UTF-8 without BOM =="
$noBomFailuresBefore = $script:FailCount
$noBomFiles = @(Get-ChildItem -LiteralPath $RepoRoot -Recurse -File -Force | Where-Object {
    ($_.Extension -eq '.md') -or ($_.Extension -eq '.json') -or ($_.Extension -eq '.mjs') -or ($_.Name -eq '.gitignore')
})

foreach ($noBomFile in $noBomFiles) {
    $relativeFile = $noBomFile.FullName.Substring($RepoRoot.Length).TrimStart('\', '/')
    if (Test-HasBom -Path $noBomFile.FullName) {
        Add-Fail ("{0}: must be UTF-8 without BOM" -f $relativeFile)
    }
}

if ($script:FailCount -eq $noBomFailuresBefore) {
    Add-Pass ("{0} markdown/JSON/MJS/.gitignore files have no BOM" -f $noBomFiles.Count)
}

# ---------------------------------------------------------------------------
# 7. Global sync
# ---------------------------------------------------------------------------
if ($SkipGlobalCheck) {
    Write-Host ""
    Write-Host "== Global sync =="
    Write-Host "[SKIP] Global sync checks skipped (-SkipGlobalCheck)"
} else {
    Write-Host ""
    Write-Host "== Global sync =="

    $expectedSkillsPath = ($RepoRootSlash + '/.agents/skills').TrimEnd('/')
    $expectedCommonPath = ($RepoRootSlash + '/.agents/rules/common').TrimEnd('/')
    $expectedCommanderPath = ($RepoRootSlash + '/.agents/rules/commander').TrimEnd('/')

    # 7.1 Antigravity skills.json
    $geminiSkillsPath = Join-Path $env:USERPROFILE '.gemini\config\skills.json'
    $geminiSkillsBefore = $script:FailCount
    if (-not (Test-Path -LiteralPath $geminiSkillsPath -PathType Leaf)) {
        Add-Fail "Global skills.json is missing (run scripts/sync.ps1)"
    } else {
        try {
            $geminiSkills = (Read-Utf8Text -Path $geminiSkillsPath) | ConvertFrom-Json
            $geminiSkillEntries = @()
            if ($null -ne $geminiSkills.entries) {
                $geminiSkillEntries = @($geminiSkills.entries)
            }
            $geminiSkillPaths = @()
            foreach ($entry in $geminiSkillEntries) {
                if ($null -ne $entry) {
                    $geminiSkillPaths += (([string]$entry.path) -replace '\\', '/').TrimEnd('/')
                }
            }
            if ($geminiSkillPaths -notcontains $expectedSkillsPath) {
                Add-Fail ("Global skills.json does not reference {0}" -f $expectedSkillsPath)
            }
        } catch {
            Add-Fail ("Global skills.json is not valid JSON: {0}" -f $_.Exception.Message)
        }
    }
    if ($script:FailCount -eq $geminiSkillsBefore) {
        Add-Pass "Global skills.json references this repository"
    }

    # 7.2 Antigravity rules.json
    $geminiRulesPath = Join-Path $env:USERPROFILE '.gemini\config\rules.json'
    $geminiRulesBefore = $script:FailCount
    if (-not (Test-Path -LiteralPath $geminiRulesPath -PathType Leaf)) {
        Add-Fail "Global rules.json is missing (run scripts/sync.ps1)"
    } else {
        try {
            $geminiRules = (Read-Utf8Text -Path $geminiRulesPath) | ConvertFrom-Json
            $geminiRuleEntries = @()
            if ($null -ne $geminiRules.entries) {
                $geminiRuleEntries = @($geminiRules.entries)
            }
            $geminiRulePaths = @()
            foreach ($entry in $geminiRuleEntries) {
                if ($null -ne $entry) {
                    $geminiRulePaths += (([string]$entry.path) -replace '\\', '/').TrimEnd('/')
                }
            }
            if ($geminiRulePaths -notcontains $expectedCommonPath) {
                Add-Fail ("Global rules.json does not reference {0}" -f $expectedCommonPath)
            }
            if ($geminiRulePaths -notcontains $expectedCommanderPath) {
                Add-Fail ("Global rules.json does not reference {0}" -f $expectedCommanderPath)
            }
        } catch {
            Add-Fail ("Global rules.json is not valid JSON: {0}" -f $_.Exception.Message)
        }
    }
    if ($script:FailCount -eq $geminiRulesBefore) {
        Add-Pass "Global rules.json references common and commander rules"
    }

    # 7.3 Generic skills junction
    $expectedSkillsTarget = Get-NormalizedPath -Path (Join-Path $RepoRoot '.agents\skills')
    $genericLinkPath = Join-Path $env:USERPROFILE '.agents\skills'
    $genericLinkBefore = $script:FailCount
    if (-not (Test-Path -LiteralPath $genericLinkPath)) {
        Add-Fail "Global junction ~/.agents/skills is missing (run scripts/sync.ps1)"
    } else {
        $genericItem = Get-Item -LiteralPath $genericLinkPath -Force
        $genericIsReparse = (($genericItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0)
        if (-not $genericIsReparse) {
            Add-Fail "~/.agents/skills exists but is not a junction"
        } else {
            $genericTarget = Get-LinkTargetPath -Item $genericItem
            if ($genericTarget -ne $expectedSkillsTarget) {
                Add-Fail ("~/.agents/skills points to '{0}' instead of '{1}'" -f $genericTarget, $expectedSkillsTarget)
            }
        }
    }
    if ($script:FailCount -eq $genericLinkBefore) {
        Add-Pass "~/.agents/skills junction points to this repository"
    }

    # 7.4 Claude skills junction (optional)
    $claudeLinkPath = Join-Path $env:USERPROFILE '.claude\skills'
    $claudeLinkBefore = $script:FailCount
    if (Test-Path -LiteralPath $claudeLinkPath) {
        $claudeItem = Get-Item -LiteralPath $claudeLinkPath -Force
        $claudeIsReparse = (($claudeItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0)
        if (-not $claudeIsReparse) {
            Add-Fail "~/.claude/skills exists but is not a junction"
        } else {
            $claudeTarget = Get-LinkTargetPath -Item $claudeItem
            if ($claudeTarget -ne $expectedSkillsTarget) {
                Add-Fail ("~/.claude/skills points to '{0}' instead of '{1}'" -f $claudeTarget, $expectedSkillsTarget)
            }
        }
    }
    if ($script:FailCount -eq $claudeLinkBefore) {
        Add-Pass "~/.claude/skills junction is valid or absent"
    }

    # 7.5 OpenCode opencode.jsonc
    $opencodeConfigPath = Join-Path $env:USERPROFILE '.config\opencode\opencode.jsonc'
    $opencodeBefore = $script:FailCount
    if (-not (Test-Path -LiteralPath $opencodeConfigPath -PathType Leaf)) {
        Add-Fail "Global opencode.jsonc is missing (run scripts/sync.ps1)"
    } else {
        try {
            $opencodeRaw = Read-Utf8Text -Path $opencodeConfigPath
            $opencodeClean = Remove-JsoncExtras -Text $opencodeRaw
            $opencodeConfig = $opencodeClean | ConvertFrom-Json

            $hasProvider = ($null -ne $opencodeConfig.PSObject.Properties['provider'])
            if (-not $hasProvider) {
                $opencodeBackupPath = $opencodeConfigPath + '.bak'
                if (Test-Path -LiteralPath $opencodeBackupPath -PathType Leaf) {
                    $backupHadProvider = $false
                    try {
                        $backupClean = Remove-JsoncExtras -Text (Read-Utf8Text -Path $opencodeBackupPath)
                        $backupConfig = $backupClean | ConvertFrom-Json
                        $backupHadProvider = ($null -ne $backupConfig.PSObject.Properties['provider'])
                    } catch {
                        $backupHadProvider = $false
                    }
                    if ($backupHadProvider) {
                        Add-Fail "Global opencode.jsonc lost the 'provider' key"
                    }
                }
            }

            $instructionsProperty = $opencodeConfig.PSObject.Properties['instructions']
            if ($null -eq $instructionsProperty) {
                Add-Fail "Global opencode.jsonc has no 'instructions'"
            } else {
                $instructionsValue = $opencodeConfig.instructions
                if (-not ($instructionsValue -is [System.Array])) {
                    Add-Fail "Global opencode.jsonc 'instructions' is not an array"
                } else {
                    $normalizedInstructions = @()
                    foreach ($instruction in @($instructionsValue)) {
                        if ($null -ne $instruction) {
                            $normalizedInstructions += (([string]$instruction) -replace '\\', '/').TrimEnd('/')
                        }
                    }
                    $expectedEnvRule = $expectedCommonPath + '/env-and-safety.md'
                    if ($normalizedInstructions -notcontains $expectedEnvRule) {
                        Add-Fail ("Global opencode.jsonc instructions do not include {0}" -f $expectedEnvRule)
                    }
                    $hasCommander = $false
                    foreach ($instruction in $normalizedInstructions) {
                        if ($instruction -match 'rules/commander') {
                            $hasCommander = $true
                        }
                    }
                    if ($hasCommander) {
                        Add-Fail "Global opencode.jsonc instructions must not include rules/commander"
                    }
                }
            }

            if ([string]$opencodeConfig.model -ne 'opencode-go/deepseek-v4.1-flash') {
                Add-Fail "Global opencode.jsonc 'model' is not 'opencode-go/deepseek-v4.1-flash'"
            }
            if ($opencodeConfig.formatter -ne $true) {
                Add-Fail "Global opencode.jsonc 'formatter' is not true"
            }
            if ($null -eq $opencodeConfig.tool_output.max_lines) {
                Add-Fail "Global opencode.jsonc has no 'tool_output.max_lines'"
            }
            if ($null -eq $opencodeConfig.agents.title.model) {
                Add-Fail "Global opencode.jsonc has no 'agents.title.model'"
            } elseif ([string]$opencodeConfig.agents.title.model -ne 'opencode/deepseek-v4.1-flash-free') {
                Add-Fail "Global opencode.jsonc 'agents.title.model' is not 'opencode/deepseek-v4.1-flash-free'"
            }
            $policiesProperty = $opencodeConfig.PSObject.Properties['policies']
            if (($null -eq $policiesProperty) -or ($null -eq $policiesProperty.Value)) {
                Add-Fail "Global opencode.jsonc has no 'policies'"
            } elseif (-not ($policiesProperty.Value -is [System.Array])) {
                Add-Fail "Global opencode.jsonc 'policies' is not an array"
            } else {
                $hasDelegateDeny = $false
                foreach ($policy in @($policiesProperty.Value)) {
                    if ($null -eq $policy) {
                        continue
                    }
                    if (([string]$policy.action -eq 'skill.use') -and ([string]$policy.resource -eq 'delegate-opencode') -and ([string]$policy.effect -eq 'deny')) {
                        $hasDelegateDeny = $true
                    }
                }
                if (-not $hasDelegateDeny) {
                    Add-Fail "Global opencode.jsonc policies do not deny skill.use for delegate-opencode"
                }
            }
        } catch {
            Add-Fail ("Global opencode.jsonc does not parse cleanly: {0}" -f $_.Exception.Message)
        }
    }
    if ($script:FailCount -eq $opencodeBefore) {
        Add-Pass "Global opencode.jsonc parses, includes only rules/common instructions, and applies defaults"
    }

    # 7.6 Antigravity hooks.json (SessionStart)
    $geminiHooksPath = Join-Path $env:USERPROFILE '.gemini\config\hooks.json'
    $geminiHooksBefore = $script:FailCount
    $expectedHookPath = $RepoRootSlash + '/.agents/hooks/session-start.mjs'
    if (-not (Test-Path -LiteralPath $geminiHooksPath -PathType Leaf)) {
        Add-Fail "Global hooks.json is missing (run scripts/sync.ps1)"
    } else {
        if (Test-HasBom -Path $geminiHooksPath) {
            Add-Fail "Global hooks.json must be UTF-8 without BOM"
        }
        try {
            $geminiHooks = (Read-Utf8Text -Path $geminiHooksPath) | ConvertFrom-Json
            $sessionStartProperty = $null
            if ($null -ne $geminiHooks) {
                $sessionStartProperty = $geminiHooks.PSObject.Properties['agentcontrol-session-start']
            }
            if (($null -eq $sessionStartProperty) -or ($null -eq $sessionStartProperty.Value)) {
                Add-Fail "Global hooks.json has no 'agentcontrol-session-start' entry"
            } else {
                $sessionStartHooks = @($sessionStartProperty.Value.SessionStart)
                if ($sessionStartHooks.Count -eq 0) {
                    Add-Fail "Global hooks.json 'agentcontrol-session-start.SessionStart' is empty"
                } else {
                    $sessionStartCommands = @()
                    foreach ($sessionStartHook in $sessionStartHooks) {
                        if (($null -ne $sessionStartHook) -and ($null -ne $sessionStartHook.PSObject.Properties['command'])) {
                            $sessionStartCommands += (([string]$sessionStartHook.command) -replace '\\', '/')
                        }
                    }
                    $referencesHook = $false
                    foreach ($sessionStartCommand in $sessionStartCommands) {
                        if ($sessionStartCommand -like ('*' + $expectedHookPath + '*')) {
                            $referencesHook = $true
                        }
                    }
                    if (-not $referencesHook) {
                        Add-Fail ("Global hooks.json SessionStart command does not reference {0}" -f $expectedHookPath)
                    }
                }
            }
        } catch {
            Add-Fail ("Global hooks.json is not valid JSON: {0}" -f $_.Exception.Message)
        }
    }
    if ($script:FailCount -eq $geminiHooksBefore) {
        Add-Pass "Global hooks.json wires the SessionStart hook"
    }
}

# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------
Write-Host ""
Write-Host ("Summary: {0} passed, {1} failed" -f $script:PassCount, $script:FailCount)

if ($script:FailCount -gt 0) {
    exit 1
}
exit 0
