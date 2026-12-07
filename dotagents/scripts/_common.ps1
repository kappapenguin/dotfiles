# Shared helpers for sync.ps1 and validate.ps1 (dot-sourced, not executed).
# Windows PowerShell 5.1 compatible.

function Test-HasBom {
    param([string]$Path)
    $stream = [System.IO.File]::OpenRead($Path)
    try {
        if ($stream.Length -lt 3) { return $false }
        $buffer = New-Object byte[] 3
        if ($stream.Read($buffer, 0, 3) -ne 3) { return $false }
        return (($buffer[0] -eq 0xEF) -and ($buffer[1] -eq 0xBB) -and ($buffer[2] -eq 0xBF))
    } finally {
        $stream.Dispose()
    }
}

function Read-Utf8Text {
    param([string]$Path)
    return [System.IO.File]::ReadAllText($Path, [System.Text.Encoding]::UTF8)
}

function Write-Utf8NoBom {
    param([string]$Path, [string]$Text)
    [System.IO.File]::WriteAllText($Path, $Text, (New-Object System.Text.UTF8Encoding $false))
}

function Get-NormalizedPath {
    param([string]$Path)
    if ([string]::IsNullOrWhiteSpace($Path)) { return '' }
    $normalized = $Path
    if ($normalized.StartsWith('\\?\UNC\')) {
        $normalized = '\\' + $normalized.Substring(8)
    } elseif ($normalized.StartsWith('\\?\')) {
        $normalized = $normalized.Substring(4)
    }
    try { $normalized = [System.IO.Path]::GetFullPath($normalized) } catch { }
    return $normalized.TrimEnd([char]'\', [char]'/')
}

function Get-LinkTargetPath {
    param([System.IO.FileSystemInfo]$Item)
    $target = $Item.Target
    if ($null -eq $target) { return '' }
    if ($target -is [System.Array]) {
        if ($target.Count -eq 0) { return '' }
        $target = $target[0]
    }
    $targetText = [string]$target
    if ([string]::IsNullOrWhiteSpace($targetText)) { return '' }
    if (-not [System.IO.Path]::IsPathRooted($targetText)) {
        $targetText = Join-Path (Split-Path -Parent $Item.FullName) $targetText
    }
    return Get-NormalizedPath -Path $targetText
}

# String-literal-aware JSONC cleanup: drops // and /* */ comments, then trailing commas.
function Remove-JsoncExtras {
    param([string]$Text)
    if ([string]::IsNullOrEmpty($Text)) { return '' }
    $stringOrComment = [regex]'(?s)(?<s>"(?:\\.|[^"\\])*")|(?<c>//[^\r\n]*|/\*.*?\*/)'
    $commentFree = $stringOrComment.Replace($Text, '${s}')
    $stringOrTrailingComma = [regex]'(?s)(?<s>"(?:\\.|[^"\\])*")|,(?<t>\s*[}\]])'
    $evaluator = [System.Text.RegularExpressions.MatchEvaluator] {
        param([System.Text.RegularExpressions.Match]$Match)
        if ($Match.Groups['s'].Success) { return $Match.Groups['s'].Value }
        return $Match.Groups['t'].Value
    }
    return $stringOrTrailingComma.Replace($commentFree, $evaluator)
}

function ConvertFrom-Jsonc {
    param([string]$Text)
    return ((Remove-JsoncExtras -Text $Text) | ConvertFrom-Json)
}

function Get-CompressedJson {
    param($Object)
    return ($Object | ConvertTo-Json -Depth 20 -Compress)
}
