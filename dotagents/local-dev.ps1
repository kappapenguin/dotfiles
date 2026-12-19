$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
$SetupCmd = (Resolve-Path (Join-Path $PSScriptRoot '..\setup.cmd')).Path
$prev = $env:DOTFILES_PY_MODULE
$env:DOTFILES_PY_MODULE = 'dotsetup.local_mode'
try {
    & $SetupCmd @args
    exit $LASTEXITCODE
} finally {
    $env:DOTFILES_PY_MODULE = $prev
}
