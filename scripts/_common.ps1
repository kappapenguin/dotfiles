# Shared helpers for sync.ps1 and validate.ps1 (dot-sourced, not executed).
# Windows PowerShell 5.1 compatible.

function Test-HasBom {
    param([string]$Path)
    $stream = [System.IO.File]::OpenRead($Path)
    try {
        if ($stream.Length -lt 3) {
            return $false
        }
        $buffer = New-Object byte[] 3
        $read = $stream.Read($buffer, 0, 3)
        if ($read -ne 3) {
            return $false
        }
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
    param(
        [string]$Path,
        [string]$Text
    )
    $encoding = New-Object System.Text.UTF8Encoding $false
    [System.IO.File]::WriteAllText($Path, $Text, $encoding)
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
