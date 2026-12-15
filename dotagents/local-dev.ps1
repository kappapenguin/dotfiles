$ErrorActionPreference = 'Stop'
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$prev = $env:PYTHONPATH
$env:PYTHONPATH = if ($prev) { "$RepoRoot;$prev" } else { $RepoRoot }
try {
    & python -m dotsetup.local_mode @args
    exit $LASTEXITCODE
} finally {
    $env:PYTHONPATH = $prev
}
