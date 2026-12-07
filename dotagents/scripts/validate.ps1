[CmdletBinding()]
param(
    [switch]$SkipGlobalCheck,
    [switch]$Help
)

if ($Help) {
    Write-Host "validate.ps1 - validate rules, skills, manifests, encoding, and global wiring"
    Write-Host "  .\scripts\validate.ps1                  Run all checks (including global sync)"
    Write-Host "  .\scripts\validate.ps1 -SkipGlobalCheck Repository-local checks only"
    Write-Host "  .\scripts\validate.ps1 -Help            Show this help"
    Write-Host "Exit codes: 0 = all passed, 1 = one or more checks failed"
    exit 0
}

. (Join-Path $PSScriptRoot '_common.ps1')

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRootSlash = $RepoRoot -replace '\\', '/'
$script:PassCount = 0
$script:FailCount = 0

function Assert-True {
    param([bool]$Condition, [string]$Message)
    if ($Condition) { Write-Host ("[PASS] " + $Message); $script:PassCount = $script:PassCount + 1 }
    else { Write-Host ("[FAIL] " + $Message); $script:FailCount = $script:FailCount + 1 }
}

function Get-Frontmatter {
    param([string]$Text)
    if ($Text -match '(?s)\A---\s*\r?\n(.*?)\r?\n---\s*(\r?\n|$)') { return $Matches[1] }
    return $null
}

function Get-FrontmatterValue {
    param([string]$Frontmatter, [string]$Key)
    if (-not ($Frontmatter -match ('(?m)^' + [regex]::Escape($Key) + ':[ \t]*(.*)$'))) { return $null }
    $value = $Matches[1].Trim()
    $quoted = (($value.Length -ge 2) -and
        ((($value[0] -eq '"') -and ($value[$value.Length - 1] -eq '"')) -or
         (($value[0] -eq "'") -and ($value[$value.Length - 1] -eq "'"))))
    if ($quoted) { return $value.Substring(1, $value.Length - 2) }
    return $value
}

function Get-RelativePath {
    param([string]$Path)
    return $Path.Substring($RepoRoot.Length).TrimStart('\', '/')
}

function Get-JsonContent {
    param([string]$Path, [string]$Label)
    try { return ((Read-Utf8Text -Path $Path) | ConvertFrom-Json) }
    catch { Assert-True $false ("{0} is not valid JSON: {1}" -f $Label, $_.Exception.Message); return $null }
}

function Test-Entries {
    param($Object, [string[]]$Expected, [string]$Label)
    $paths = @()
    foreach ($entry in @($Object.entries)) { if ($null -ne $entry) { $paths += (([string]$entry.path) -replace '\\', '/').TrimEnd('/') } }
    foreach ($want in $Expected) { Assert-True ($paths -contains $want) ("{0} references {1}" -f $Label, $want) }
}

function Test-Junction {
    param([string]$Component, [string]$LinkPath, [string]$Expected, [switch]$Optional)
    if (-not (Test-Path -LiteralPath $LinkPath)) {
        if (-not $Optional) { Assert-True $false ("{0} is missing (run scripts/sync.ps1)" -f $Component) }
        return
    }
    $item = Get-Item -LiteralPath $LinkPath -Force
    $isReparse = (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0)
    Assert-True ($isReparse -and ((Get-LinkTargetPath -Item $item) -eq $Expected)) ("{0} is a junction to this repository" -f $Component)
}

function Test-OpenCodeGlobal {
    param([string]$ConfigPath, [string]$EnvRule)
    Assert-True (Test-Path -LiteralPath $ConfigPath -PathType Leaf) 'Global opencode.jsonc exists'
    if (-not (Test-Path -LiteralPath $ConfigPath -PathType Leaf)) { return }
    try { $config = ConvertFrom-Jsonc -Text (Read-Utf8Text -Path $ConfigPath) }
    catch { Assert-True $false ("Global opencode.jsonc does not parse cleanly: {0}" -f $_.Exception.Message); return }
    if ($null -eq $config) { Assert-True $false 'Global opencode.jsonc is empty'; return }
    if ($null -eq $config.PSObject.Properties['provider']) {
        $backupPath = $ConfigPath + '.bak'
        if (Test-Path -LiteralPath $backupPath -PathType Leaf) {
            try {
                $backup = ConvertFrom-Jsonc -Text (Read-Utf8Text -Path $backupPath)
                if ($null -ne $backup.PSObject.Properties['provider']) { Assert-True $false "Global opencode.jsonc lost the 'provider' key" }
            } catch { }
        }
    }
    $instructions = @()
    foreach ($entry in @($config.instructions)) { if ($null -ne $entry) { $instructions += (([string]$entry) -replace '\\', '/').TrimEnd('/') } }
    $onlyCommon = ((-not (@($instructions | Where-Object { $_ -match 'rules/commander' }).Count)) -and ($instructions -contains $EnvRule))
    Assert-True (($config.instructions -is [System.Array]) -and $onlyCommon) 'Global opencode.jsonc instructions are an array of rules/common only'
    foreach ($entry in @($config.instructions)) {
        if ($null -eq $entry) { continue }
        $instructionPath = [string]$entry
        if ($instructionPath -match '^https?://') { continue }
        $resolvedEntry = $instructionPath
        if ($resolvedEntry.StartsWith('~/') -or $resolvedEntry.StartsWith('~\')) { $resolvedEntry = Join-Path $env:USERPROFILE $resolvedEntry.Substring(2) }
        Assert-True (Test-Path -LiteralPath $resolvedEntry -PathType Leaf) ("Global opencode.jsonc instruction '{0}' exists" -f $instructionPath)
    }
    Assert-True ([string]$config.model -eq 'opencode-go/deepseek-v4.1-flash') "Global opencode.jsonc 'model' is opencode-go/deepseek-v4.1-flash"
    Assert-True ($config.formatter -eq $true) "Global opencode.jsonc 'formatter' is true"
    Assert-True ($null -ne $config.tool_output.max_lines) "Global opencode.jsonc has 'tool_output.max_lines'"
    Assert-True ([string]$config.agents.title.model -eq 'opencode/deepseek-v4.1-flash-free') "Global opencode.jsonc 'agents.title.model' is opencode/deepseek-v4.1-flash-free"
    $deniesDelegate = @($config.policies | Where-Object {
        ($null -ne $_) -and ([string]$_.action -eq 'skill.use') -and ([string]$_.resource -eq 'delegate-opencode') -and ([string]$_.effect -eq 'deny')
    }).Count -gt 0
    Assert-True ($deniesDelegate -and ($config.policies -is [System.Array])) 'Global opencode.jsonc policies deny skill.use for delegate-opencode'
}

function Test-HooksGlobal {
    param([string]$HooksPath, [string]$HookPath)
    Assert-True (Test-Path -LiteralPath $HooksPath -PathType Leaf) 'Global hooks.json exists'
    if (-not (Test-Path -LiteralPath $HooksPath -PathType Leaf)) { return }
    Assert-True (-not (Test-HasBom -Path $HooksPath)) 'Global hooks.json has no BOM'
    $hooks = Get-JsonContent -Path $HooksPath -Label 'Global hooks.json'
    if ($null -eq $hooks) { return }
    $entry = $hooks.PSObject.Properties['dotagents-session-start']
    Assert-True ($null -eq $hooks.PSObject.Properties['agentcontrol-session-start']) 'Global hooks.json has no legacy agentcontrol-session-start entry'
    $commands = @()
    if (($null -ne $entry) -and ($null -ne $entry.Value)) {
        foreach ($hook in @($entry.Value.SessionStart)) {
            if (($null -ne $hook) -and ($null -ne $hook.PSObject.Properties['command'])) { $commands += (([string]$hook.command) -replace '\\', '/') }
        }
    }
    Assert-True ($commands.Count -gt 0) 'Global hooks.json SessionStart has an entry'
    Assert-True (@($commands | Where-Object { $_ -like ('*' + $HookPath + '*') }).Count -gt 0) 'Global hooks.json SessionStart references the hook script'
}

# Single repository scan, reused by the portability, PowerShell, and BOM checks.
$repoFiles = @(Get-ChildItem -LiteralPath $RepoRoot -Recurse -File -Force | Where-Object {
    ($_.FullName -notmatch '[\\/]\.git([\\/]|$)') -and ($_.Name -notlike '*.bak')
})

# --- 1. Skills ---
Write-Host "`n== Skills =="
$skillsDir = Join-Path $RepoRoot '.agents\skills'
$skillDirectories = @()
if (Test-Path -LiteralPath $skillsDir -PathType Container) {
    $skillDirectories = @(Get-ChildItem -LiteralPath $skillsDir -Directory | Sort-Object Name)
}
Assert-True ($skillDirectories.Count -gt 0) ("Found {0} skill directories under .agents/skills" -f $skillDirectories.Count)

foreach ($skillDirectory in $skillDirectories) {
    $skillName = $skillDirectory.Name
    $skillFile = Join-Path $skillDirectory.FullName 'SKILL.md'
    $prefix = "Skill '$skillName'"
    if (-not (Test-Path -LiteralPath $skillFile -PathType Leaf)) { Assert-True $false ($prefix + ': SKILL.md is missing'); continue }
    Assert-True (-not (Test-HasBom -Path $skillFile)) ($prefix + ': SKILL.md has no BOM')
    $skillText = Read-Utf8Text -Path $skillFile
    $frontmatter = Get-Frontmatter -Text $skillText
    Assert-True ($null -ne $frontmatter) ($prefix + ': has YAML frontmatter')
    if ($null -eq $frontmatter) { continue }
    $declaredName = Get-FrontmatterValue -Frontmatter $frontmatter -Key 'name'
    Assert-True (-not [string]::IsNullOrWhiteSpace($declaredName)) ($prefix + ': frontmatter name is set')
    if (-not [string]::IsNullOrWhiteSpace($declaredName)) {
        Assert-True ($declaredName -eq $skillName) ($prefix + ': name matches folder')
        Assert-True ($declaredName -match '^[a-z0-9]+(-[a-z0-9]+)*$') ($prefix + ': name is kebab-case')
        Assert-True ($declaredName.Length -le 64) ($prefix + ': name <= 64 characters')
    }
    $description = Get-FrontmatterValue -Frontmatter $frontmatter -Key 'description'
    Assert-True (-not [string]::IsNullOrWhiteSpace($description)) ($prefix + ': description is set')
    Assert-True ([string]::IsNullOrWhiteSpace($description) -or ($description.Length -le 200)) ($prefix + ': description <= 200 characters')
    Assert-True ((-not [string]::IsNullOrWhiteSpace($description)) -and ($description -match '(?i)\b(don''t|do not|never)\s+use\b')) ($prefix + ': description has a negative trigger')
    Assert-True ((Get-Item -LiteralPath $skillFile).Length -le 2500) ($prefix + ': SKILL.md <= 2,500 bytes')
    Assert-True ([System.IO.File]::ReadAllLines($skillFile, [System.Text.Encoding]::UTF8).Length -le 40) ($prefix + ': SKILL.md <= 40 lines')
    foreach ($linkMatch in [regex]::Matches($skillText, '\[[^\]]*\]\(([^)]+)\)')) {
        $linkTarget = $linkMatch.Groups[1].Value.Trim()
        if ($linkTarget.StartsWith('<')) {
            $closeIndex = $linkTarget.IndexOf('>')
            if ($closeIndex -gt 0) { $linkTarget = $linkTarget.Substring(1, $closeIndex - 1) }
        }
        $linkTarget = ($linkTarget -split '\s+')[0] -replace '#.*$', ''
        if (($linkTarget -match '^(https?://|#|mailto:)') -or [string]::IsNullOrWhiteSpace($linkTarget) -or [System.IO.Path]::IsPathRooted($linkTarget)) { continue }
        $resolvedTarget = Join-Path $skillDirectory.FullName ([System.Uri]::UnescapeDataString($linkTarget))
        Assert-True (Test-Path -LiteralPath $resolvedTarget) ("{0}: link '{1}' resolves" -f $prefix, $linkTarget)
    }
}

# --- 2. Rules ---
Write-Host "`n== Rules =="
$validTriggers = @('always_on', 'glob', 'model_decision', 'manual')
$commonRulesDir = Join-Path $RepoRoot '.agents\rules\common'
foreach ($ruleDirectory in @($commonRulesDir, (Join-Path $RepoRoot '.agents\rules\commander'))) {
    $relativeDir = Get-RelativePath -Path $ruleDirectory
    if (-not (Test-Path -LiteralPath $ruleDirectory -PathType Container)) { Assert-True $false ("Rule directory is missing: {0}" -f $relativeDir); continue }
    $isCommon = ((Get-NormalizedPath -Path $ruleDirectory) -eq (Get-NormalizedPath -Path $commonRulesDir))
    $ruleFiles = @(Get-ChildItem -LiteralPath $ruleDirectory -Filter '*.md' -File | Sort-Object Name)
    Assert-True ($ruleFiles.Count -gt 0) ("Found {0} rule files in {1}" -f $ruleFiles.Count, $relativeDir)
    foreach ($ruleFile in $ruleFiles) {
        $prefix = "Rule '" + (Get-RelativePath -Path $ruleFile.FullName) + "'"
        Assert-True (-not (Test-HasBom -Path $ruleFile.FullName)) ($prefix + ': no BOM')
        $ruleText = Read-Utf8Text -Path $ruleFile.FullName
        $frontmatter = Get-Frontmatter -Text $ruleText
        Assert-True ($null -ne $frontmatter) ($prefix + ': has YAML frontmatter')
        if ($null -ne $frontmatter) {
            $trigger = Get-FrontmatterValue -Frontmatter $frontmatter -Key 'trigger'
            Assert-True ($validTriggers -contains $trigger) ($prefix + ': trigger is one of ' + ($validTriggers -join ', '))
        }
        if ($isCommon) { Assert-True (-not ($ruleText -match '(delegate_task|opencode-delegation|providerInstanceId)')) ($prefix + ': no delegation terms in rules/common') }
        Assert-True ([System.IO.File]::ReadAllLines($ruleFile.FullName, [System.Text.Encoding]::UTF8).Length -le 25) ($prefix + ': <= 25 lines')
        Assert-True ($ruleFile.Length -le 1800) ($prefix + ': <= 1,800 bytes')
    }
}

# --- 3. Repository docs (AGENTS.md and README.md) ---
Write-Host "`n== Repository docs =="
$agentsPath = Join-Path $RepoRoot 'AGENTS.md'
Assert-True (Test-Path -LiteralPath $agentsPath -PathType Leaf) 'Root AGENTS.md exists'
if (Test-Path -LiteralPath $agentsPath -PathType Leaf) {
    Assert-True (-not (Test-HasBom -Path $agentsPath)) 'Root AGENTS.md has no BOM'
    Assert-True ([System.IO.File]::ReadAllLines($agentsPath, [System.Text.Encoding]::UTF8).Length -le 20) 'Root AGENTS.md <= 20 lines'
    Assert-True ((Get-Item -LiteralPath $agentsPath).Length -le 1500) 'Root AGENTS.md <= 1,500 bytes'
}
$readmePath = Join-Path $RepoRoot 'README.md'
$readmeText = ''
$readmeExists = Test-Path -LiteralPath $readmePath -PathType Leaf
Assert-True $readmeExists 'Root README.md exists'
if ($readmeExists) { $readmeText = Read-Utf8Text -Path $readmePath }
$skillNames = @($skillDirectories | ForEach-Object { $_.Name })
foreach ($skillName in $skillNames) { Assert-True ($readmeText.Contains('`' + $skillName + '`')) ("README.md documents skill '{0}'" -f $skillName) }
foreach ($rowMatch in [regex]::Matches($readmeText, '(?m)^\|\s*`([a-z0-9]+(?:-[a-z0-9]+)*)`\s*\|')) {
    Assert-True ($skillNames -contains $rowMatch.Groups[1].Value) ("README.md skill row '{0}' matches an existing skill" -f $rowMatch.Groups[1].Value)
}

# --- 4. Local manifest ---
Write-Host "`n== Local manifest =="
$manifestPath = Join-Path $RepoRoot '.agents\rules.json'
Assert-True (Test-Path -LiteralPath $manifestPath -PathType Leaf) 'Local manifest exists: .agents/rules.json'
if (Test-Path -LiteralPath $manifestPath -PathType Leaf) {
    Assert-True (-not (Test-HasBom -Path $manifestPath)) '.agents/rules.json has no BOM'
    $manifest = Get-JsonContent -Path $manifestPath -Label '.agents/rules.json'
    if ($null -ne $manifest) {
        $entries = @($manifest.entries)
        Assert-True ($entries.Count -gt 0) '.agents/rules.json has entries'
        $rootFull = [System.IO.Path]::GetFullPath($RepoRoot).TrimEnd([char]'\', [char]'/')
        foreach ($entry in $entries) {
            if (($null -eq $entry) -or [string]::IsNullOrWhiteSpace([string]$entry.path)) { Assert-True $false '.agents/rules.json entry has a path'; continue }
            $entryPath = [string]$entry.path
            $absoluteEntry = $entryPath
            if (-not [System.IO.Path]::IsPathRooted($absoluteEntry)) { $absoluteEntry = Join-Path $RepoRoot $absoluteEntry }
            $absoluteEntry = [System.IO.Path]::GetFullPath($absoluteEntry)
            Assert-True ($absoluteEntry.StartsWith($rootFull, [System.StringComparison]::OrdinalIgnoreCase)) (".agents/rules.json entry '{0}' is inside the repository" -f $entryPath)
            Assert-True (Test-Path -LiteralPath $absoluteEntry) (".agents/rules.json entry '{0}' exists" -f $entryPath)
        }
    }
}

# --- 5. Local defaults and SessionStart hook ---
Write-Host "`n== Local defaults and hooks =="
$defaultsPath = Join-Path $RepoRoot '.agents\opencode.defaults.json'
Assert-True (Test-Path -LiteralPath $defaultsPath -PathType Leaf) 'Local defaults exist: .agents/opencode.defaults.json'
if (Test-Path -LiteralPath $defaultsPath -PathType Leaf) {
    Assert-True (-not (Test-HasBom -Path $defaultsPath)) '.agents/opencode.defaults.json has no BOM'
    $defaults = Get-JsonContent -Path $defaultsPath -Label '.agents/opencode.defaults.json'
    if ($null -ne $defaults) {
        foreach ($key in @('model', 'formatter', 'tool_output', 'agents', 'policies')) {
            Assert-True ($null -ne $defaults.PSObject.Properties[$key]) (".agents/opencode.defaults.json has '{0}'" -f $key)
        }
        Assert-True ($null -ne $defaults.agents.title.model) ".agents/opencode.defaults.json has 'agents.title.model'"
    }
}
$hookScriptPath = Join-Path $RepoRoot '.agents\hooks\session-start.mjs'
Assert-True (Test-Path -LiteralPath $hookScriptPath -PathType Leaf) 'SessionStart hook exists: .agents/hooks/session-start.mjs'
if (Test-Path -LiteralPath $hookScriptPath -PathType Leaf) {
    Assert-True (-not (Test-HasBom -Path $hookScriptPath)) '.agents/hooks/session-start.mjs has no BOM'
    $nodeCommand = Get-Command node -ErrorAction SilentlyContinue
    if ($null -ne $nodeCommand) {
        & $nodeCommand.Source --check $hookScriptPath
        Assert-True ($LASTEXITCODE -eq 0) ".agents/hooks/session-start.mjs passes 'node --check'"
    }
}

# --- 6. Portability ---
Write-Host "`n== Portability =="
$userPathRegex = New-Object System.Text.RegularExpressions.Regex(
    ('([A-Za-z]:[\\/]+Users[\\/]+' + [regex]::Escape([Environment]::UserName) + ')'),
    [System.Text.RegularExpressions.RegexOptions]::IgnoreCase)
$portable = $true
foreach ($repoFile in $repoFiles) {
    try { $fileText = Read-Utf8Text -Path $repoFile.FullName }
    catch { Assert-True $false ("Could not read file: {0}" -f (Get-RelativePath -Path $repoFile.FullName)); $portable = $false; continue }
    if ($userPathRegex.IsMatch($fileText)) {
        Assert-True $false ("Hardcoded machine path for the current user found in {0}" -f (Get-RelativePath -Path $repoFile.FullName))
        $portable = $false
    }
}
Assert-True $portable ("No hardcoded user paths in {0} files" -f $repoFiles.Count)

# --- 7. PowerShell scripts ---
Write-Host "`n== PowerShell scripts =="
$powerShellFiles = @($repoFiles | Where-Object { $_.Extension -eq '.ps1' } | Sort-Object FullName)
Assert-True ($powerShellFiles.Count -gt 0) ("Found {0} PowerShell scripts" -f $powerShellFiles.Count)
foreach ($powerShellFile in $powerShellFiles) {
    $relativeScript = Get-RelativePath -Path $powerShellFile.FullName
    Assert-True (Test-HasBom -Path $powerShellFile.FullName) ("{0}: UTF-8 with BOM" -f $relativeScript)
    $tokens = $null
    $parseErrors = $null
    $null = [System.Management.Automation.Language.Parser]::ParseFile($powerShellFile.FullName, [ref]$tokens, [ref]$parseErrors)
    $parseErrorCount = @($parseErrors).Count
    $parseMessage = ("{0}: parses without errors" -f $relativeScript)
    if ($parseErrorCount -gt 0) { $parseMessage = $parseMessage + ' (' + $parseErrors[0].Message + ')' }
    Assert-True ($parseErrorCount -eq 0) $parseMessage
}

# --- 8. UTF-8 without BOM (markdown / JSON / MJS / .gitignore) and global sync ---
Write-Host "`n== UTF-8 without BOM =="
$noBomFiles = @($repoFiles | Where-Object {
    ($_.Extension -eq '.md') -or ($_.Extension -eq '.json') -or ($_.Extension -eq '.mjs') -or ($_.Name -eq '.gitignore')
})
foreach ($noBomFile in $noBomFiles) {
    Assert-True (-not (Test-HasBom -Path $noBomFile.FullName)) ("{0}: UTF-8 without BOM" -f (Get-RelativePath -Path $noBomFile.FullName))
}
Assert-True ($noBomFiles.Count -gt 0) ("Checked {0} markdown/JSON/MJS/.gitignore files" -f $noBomFiles.Count)

Write-Host "`n== Global sync =="
if ($SkipGlobalCheck) {
    Write-Host "[SKIP] Global sync checks skipped (-SkipGlobalCheck)"
} else {
    $expectedSkillsPath = ($RepoRootSlash + '/.agents/skills').TrimEnd('/')
    $expectedCommonPath = ($RepoRootSlash + '/.agents/rules/common').TrimEnd('/')
    $expectedCommanderPath = ($RepoRootSlash + '/.agents/rules/commander').TrimEnd('/')
    foreach ($manifestCheck in @(
        @{ File = 'skills.json'; Expected = @($expectedSkillsPath) },
        @{ File = 'rules.json'; Expected = @($expectedCommonPath, $expectedCommanderPath) }
    )) {
        $path = Join-Path $env:USERPROFILE ('.gemini\config\' + $manifestCheck.File)
        $label = 'Global ' + $manifestCheck.File
        Assert-True (Test-Path -LiteralPath $path -PathType Leaf) ($label + ' exists')
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { continue }
        $data = Get-JsonContent -Path $path -Label $label
        if ($null -ne $data) { Test-Entries -Object $data -Expected $manifestCheck.Expected -Label $label }
    }
    $expectedSkillsTarget = Get-NormalizedPath -Path (Join-Path $RepoRoot '.agents\skills')
    Test-Junction -Component '~/.agents/skills junction' -LinkPath (Join-Path $env:USERPROFILE '.agents\skills') -Expected $expectedSkillsTarget
    Test-Junction -Component '~/.claude/skills junction' -LinkPath (Join-Path $env:USERPROFILE '.claude\skills') -Expected $expectedSkillsTarget -Optional
    Test-OpenCodeGlobal -ConfigPath (Join-Path $env:USERPROFILE '.config\opencode\opencode.jsonc') -EnvRule ($expectedCommonPath + '/env-and-safety.md')
    Test-HooksGlobal -HooksPath (Join-Path $env:USERPROFILE '.gemini\config\hooks.json') -HookPath ($RepoRootSlash + '/.agents/hooks/session-start.mjs')
}

# --- Summary ---
Write-Host ""
Write-Host ("Summary: {0} passed, {1} failed" -f $script:PassCount, $script:FailCount)
if ($script:FailCount -gt 0) { exit 1 }
exit 0
