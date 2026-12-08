[CmdletBinding()]
param(
    [string]$SpecFile,
    [string]$Prompt,
    [string]$Model = "opencode-go/deepseek-v4.1-flash",
    [string]$WorkingDirectory = ".",
    [switch]$DryRun,
    [switch]$Help
)

function Fail {
    param([string]$Message)
    [Console]::Error.WriteLine("ERROR: " + $Message)
    exit 1
}

if ($Help) {
    Write-Host "delegate-opencode.ps1 - run an OpenCode Go worker from a self-contained spec"
    Write-Host "  .\delegate-opencode.ps1 -SpecFile <path> | -Prompt <text> [-WorkingDirectory <dir>] [-DryRun]"
    Write-Host "  -SpecFile UTF-8 file / -Prompt inline text / -Model (default opencode-go/deepseek-v4.1-flash)"
    Write-Host "  -WorkingDirectory (default .) / -DryRun (print command, model, dir, spec bytes) / -Help"
    Write-Host "Notes: prefer -SpecFile on Windows; default model is opencode-go/deepseek-v4.1-flash"
    Write-Host "       (backup models listed in SKILL.md); deepseek-v4-pro is rejected."
    exit 0
}

if ([string]::IsNullOrWhiteSpace($Model)) { Fail "Model cannot be empty. Default: 'opencode-go/deepseek-v4.1-flash'; backups in SKILL.md." }
if ($Model -imatch 'deepseek-v4(\.[0-9]+)*-pro') { Fail "Model '$Model' is forbidden (deepseek-v4-pro is rejected). Default: 'opencode-go/deepseek-v4.1-flash'; backups in SKILL.md." }

$hasSpec = -not [string]::IsNullOrWhiteSpace($SpecFile)
$hasPrompt = -not [string]::IsNullOrWhiteSpace($Prompt)
if ($hasSpec -and $hasPrompt) { Fail "Provide either -SpecFile or -Prompt, not both. Use -Help for usage." }
if (-not $hasSpec -and -not $hasPrompt) { Fail "Provide -SpecFile or -Prompt. Use -Help for usage." }

$specText = $Prompt
if ($hasSpec) {
    if (-not (Test-Path -LiteralPath $SpecFile -PathType Leaf)) { Fail "Spec file not found: $SpecFile" }
    $specText = [System.IO.File]::ReadAllText((Resolve-Path -LiteralPath $SpecFile).Path, [System.Text.Encoding]::UTF8)
}
if ([string]::IsNullOrWhiteSpace($specText)) { Fail "The spec / prompt is empty." }
if (-not (Test-Path -LiteralPath $WorkingDirectory -PathType Container)) { Fail "Working directory not found: $WorkingDirectory" }
$resolvedDir = (Resolve-Path -LiteralPath $WorkingDirectory).Path
$standalonePrompt = 'Execute the instructions provided via stdin.'
$commandText = 'opencode run -m "' + $Model + '" --auto --standalone "' + $standalonePrompt + '"'

if ($DryRun) {
    Write-Host "Working directory: $resolvedDir"
    Write-Host "Model: $Model"
    Write-Host "Command: $commandText"
    Write-Host ("Spec bytes: {0}" -f [System.Text.Encoding]::UTF8.GetByteCount($specText))
    exit 0
}
if ($null -eq (Get-Command opencode -ErrorAction SilentlyContinue)) { Fail "The 'opencode' command was not found on PATH." }

$exitCode = 1
$prevOutputEncoding = $OutputEncoding
Push-Location $resolvedDir
try {
    $OutputEncoding = New-Object System.Text.UTF8Encoding($false)
    $specText | & opencode run -m $Model --auto --standalone $standalonePrompt
    $exitCode = if ($null -eq $LASTEXITCODE) { if ($?) { 0 } else { 1 } } else { [int]$LASTEXITCODE }
}
finally {
    $OutputEncoding = $prevOutputEncoding
    Pop-Location
}

exit $exitCode
