$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$PyCheck = "import sys; sys.exit(0 if sys.platform == 'win32' and sys.version_info >= (3, 12) else 1)"
function Test-Py([string]$Cmd, [string[]]$Prefix) {
    if (-not (Get-Command $Cmd -ErrorAction SilentlyContinue)) { return $false }
    try { & $Cmd @Prefix -c $PyCheck *> $null; return ($LASTEXITCODE -eq 0) } catch { return $false }
}
$prev = $env:PYTHONPATH
$env:PYTHONPATH = if ($prev) { "$RepoRoot;$prev" } else { $RepoRoot }
try {
    foreach ($ver in @('-3', '-3.15', '-3.14', '-3.13', '-3.12')) {
        if (Test-Py 'py' @($ver)) { & py $ver -m dotsetup.local_mode @args; exit $LASTEXITCODE }
    }
    foreach ($cand in @('python', 'python3')) {
        if (Test-Py $cand @()) { & $cand -m dotsetup.local_mode @args; exit $LASTEXITCODE }
    }
    [Console]::Error.WriteLine('Python 3.12+ not found. Install via: winget install -e --id Python.Python.3.15')
    exit 1
} finally {
    $env:PYTHONPATH = $prev
}
