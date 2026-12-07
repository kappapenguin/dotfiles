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
    Write-Host "delegate-opencode.ps1 - run an OpenCode Go worker with a self-contained spec"
    Write-Host ""
    Write-Host "Usage:"
    Write-Host "  .\delegate-opencode.ps1 -SpecFile <path> [-WorkingDirectory <dir>] [-DryRun]"
    Write-Host "  .\delegate-opencode.ps1 -Prompt `"<instructions>`" [-WorkingDirectory <dir>] [-DryRun]"
    Write-Host ""
    Write-Host "Parameters:"
    Write-Host "  -SpecFile          Path to a UTF-8 spec / prompt file."
    Write-Host "  -Prompt            Inline prompt text (alternative to -SpecFile)."
    Write-Host "  -Model             OpenCode model (default: opencode-go/deepseek-v4.1-flash)."
    Write-Host "  -WorkingDirectory  Directory the worker runs in (default: current directory)."
    Write-Host "  -DryRun            Print the resolved command, model, directory, and spec size."
    Write-Host "  -Help              Show this help."
    Write-Host ""
    Write-Host "Examples:"
    Write-Host "  .\delegate-opencode.ps1 -Help"
    Write-Host "  .\delegate-opencode.ps1 -DryRun -Prompt `"List the files and summarize the repo.`""
    Write-Host "  .\delegate-opencode.ps1 -SpecFile .\spec.md -WorkingDirectory .\project"
    Write-Host ""
    Write-Host "Notes:"
    Write-Host "  - On Windows, prefer -SpecFile over piping long prompts through the shell."
    Write-Host "  - Only opencode-go/deepseek-v4.1-flash is allowed; deepseek-v4-pro is rejected."
    exit 0
}

if ($Model -match 'deepseek-v4-pro') {
    Fail "Model '$Model' is forbidden. Use 'opencode-go/deepseek-v4.1-flash' only."
}

$hasSpec = -not [string]::IsNullOrWhiteSpace($SpecFile)
$hasPrompt = -not [string]::IsNullOrWhiteSpace($Prompt)

if ($hasSpec -and $hasPrompt) {
    Fail "Provide either -SpecFile or -Prompt, not both. Use -Help for usage."
}
if (-not $hasSpec -and -not $hasPrompt) {
    Fail "Provide -SpecFile or -Prompt. Use -Help for usage."
}

$specText = $null

if ($hasSpec) {
    if (-not (Test-Path -LiteralPath $SpecFile -PathType Leaf)) {
        Fail "Spec file not found: $SpecFile"
    }
    $resolvedSpec = (Resolve-Path -LiteralPath $SpecFile).Path
    $specText = [System.IO.File]::ReadAllText($resolvedSpec, [System.Text.Encoding]::UTF8)
} else {
    $specText = $Prompt
}

if ([string]::IsNullOrWhiteSpace($specText)) {
    Fail "The spec / prompt is empty."
}

if (-not (Test-Path -LiteralPath $WorkingDirectory -PathType Container)) {
    Fail "Working directory not found: $WorkingDirectory"
}
$resolvedDir = (Resolve-Path -LiteralPath $WorkingDirectory).Path

$standalonePrompt = 'Execute the instructions provided via stdin.'
$commandText = 'opencode run -m ' + $Model + ' --auto --standalone "' + $standalonePrompt + '"'

if ($DryRun) {
    $specBytes = [System.Text.Encoding]::UTF8.GetByteCount($specText)
    Write-Host "Working directory: $resolvedDir"
    Write-Host "Model: $Model"
    Write-Host "Command: $commandText"
    Write-Host "Spec bytes: $specBytes"
    exit 0
}

$opencodeCommand = Get-Command opencode -ErrorAction SilentlyContinue
if ($null -eq $opencodeCommand) {
    Fail "The 'opencode' command was not found on PATH."
}

Push-Location $resolvedDir
try {
    $specText | & opencode run -m $Model --auto --standalone $standalonePrompt
} finally {
    Pop-Location
}

exit $LASTEXITCODE
