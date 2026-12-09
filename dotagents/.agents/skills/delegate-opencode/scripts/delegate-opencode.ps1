[CmdletBinding()]
param(
    [string]$SpecFile,
    [string]$Prompt,
    [string]$Profile,
    [string]$Model,
    [string]$WorkingDirectory = ".",
    [switch]$Loop,
    [string]$VerifyCommand,
    [int]$MaxIterations = 10,
    [int]$MaxConsecutiveFailures = 2,
    [switch]$AllowMainBranch,
    [switch]$DryRun,
    [switch]$Help
)

function Fail {
    param([string]$Message)
    [Console]::Error.WriteLine("ERROR: " + $Message)
    exit 1
}

function Resolve-RealDir {
    param([string]$Path)
    $cur = Get-Item -LiteralPath $Path -Force
    $parts = @()
    while ($null -ne $cur) {
        if ($cur.Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
            $target = $null
            if ($cur.PSObject.Properties['Target'] -and $cur.Target) {
                $target = if ($cur.Target -is [array]) { [string]$cur.Target[0] } else { [string]$cur.Target }
            }
            elseif ($cur.PSObject.Properties['LinkTarget'] -and $cur.LinkTarget) {
                $target = [string]$cur.LinkTarget
            }
            if (-not [string]::IsNullOrWhiteSpace($target)) {
                $target = $target -replace '^\\\?\?\\', ''
                if (-not [System.IO.Path]::IsPathRooted($target)) {
                    $parent = Split-Path -Path $cur.FullName -Parent
                    $target = [System.IO.Path]::GetFullPath((Join-Path $parent $target))
                }
                $rebuilt = $target
                for ($i = $parts.Count - 1; $i -ge 0; $i--) {
                    $rebuilt = Join-Path $rebuilt $parts[$i]
                }
                return Resolve-RealDir $rebuilt
            }
        }
        $parentPath = Split-Path -Path $cur.FullName -Parent
        if ([string]::IsNullOrEmpty($parentPath) -or $parentPath -eq $cur.FullName) { break }
        $parts += $cur.Name
        $cur = Get-Item -LiteralPath $parentPath -Force
    }
    return (Resolve-Path -LiteralPath $Path).Path
}

function Read-ModelsJson {
    param([string]$FilePath)
    if ([string]::IsNullOrWhiteSpace($FilePath) -or (-not (Test-Path -LiteralPath $FilePath -PathType Leaf))) {
        return $null
    }
    try {
        $raw = [System.IO.File]::ReadAllText($FilePath, [System.Text.Encoding]::UTF8)
        $obj = $raw | ConvertFrom-Json
    }
    catch {
        Fail "Invalid JSON in '$FilePath': $($_.Exception.Message)"
    }
    if ($null -eq $obj -or ($obj -isnot [PSCustomObject])) {
        Fail "Expected a JSON object in '$FilePath'."
    }
    return $obj
}

if ($Help) {
    Write-Host "delegate-opencode.ps1 - run an OpenCode worker (single-shot or recursive autonomous loop)"
    Write-Host "  .\delegate-opencode.ps1 -SpecFile <path> | -Prompt <text> [-Profile <name>] [-Model <model|auto>] [-WorkingDirectory <dir>] [-DryRun]"
    Write-Host "  -SpecFile UTF-8 file / -Prompt inline text / -Profile (default, worker-max, local-max, worker-local, auto)"
    Write-Host "  -Model (default from resolved profile; 'auto' uses OpenCode default)"
    Write-Host "  -Loop (recursive completion loop) / -VerifyCommand <cmd> / -MaxIterations <N=10> / -MaxConsecutiveFailures <N=2> / -AllowMainBranch"
    Write-Host "  -WorkingDirectory (default .) / -DryRun (print plan, model, dir, spec bytes) / -Help"
    Write-Host "Notes: prefer -SpecFile on Windows; precedence is -Model > DOTAGENTS_WORKER_MODEL >"
    Write-Host "       project .agents/models[.local].json > models.local.json > models.json (supports 'extends' & 'runtime')."
    Write-Host "       Loop exit codes: 0=DONE, 1=usage/guard error, 2=ESCALATE/max-failures stop for Orchestrator, 3=max-iterations."
    exit 0
}

if ($MaxIterations -lt 1) { Fail "MaxIterations must be >= 1." }
if ($MaxConsecutiveFailures -lt 1) { Fail "MaxConsecutiveFailures must be >= 1." }

$modelGiven = $PSBoundParameters.ContainsKey('Model')
if ($modelGiven -and [string]::IsNullOrWhiteSpace($Model)) {
    Fail "Model cannot be empty. Pass a model ID, 'auto', or omit -Model to use models.json."
}
$profileGiven = $PSBoundParameters.ContainsKey('Profile')
if ($profileGiven -and [string]::IsNullOrWhiteSpace($Profile)) {
    Fail "Profile cannot be empty. Pass a profile name or omit -Profile."
}

if (-not (Test-Path -LiteralPath $WorkingDirectory -PathType Container)) { Fail "Working directory not found: $WorkingDirectory" }
$resolvedDir = (Resolve-Path -LiteralPath $WorkingDirectory).Path

$baseModelsPath = if (-not [string]::IsNullOrWhiteSpace($env:DOTAGENTS_MODELS_FILE)) {
    $env:DOTAGENTS_MODELS_FILE.Trim()
}
else {
    $realScriptDir = Resolve-RealDir $PSScriptRoot
    [System.IO.Path]::GetFullPath((Join-Path $realScriptDir "..\..\..\models.json"))
}
$xdgConfig = if (-not [string]::IsNullOrWhiteSpace($env:XDG_CONFIG_HOME)) {
    $env:XDG_CONFIG_HOME.Trim()
}
elseif (-not [string]::IsNullOrWhiteSpace($env:USERPROFILE)) {
    Join-Path $env:USERPROFILE ".config"
}
else {
    Join-Path $HOME ".config"
}
$localModelsPath = Join-Path $xdgConfig "dotagents\models.local.json"
$projModelsPath = Join-Path $resolvedDir ".agents\models.json"
$projLocalModelsPath = Join-Path $resolvedDir ".agents\models.local.json"
if ($projModelsPath -ieq $baseModelsPath) { $projModelsPath = "" }
if ($projLocalModelsPath -ieq $localModelsPath) { $projLocalModelsPath = "" }

$baseModels = Read-ModelsJson $baseModelsPath
$localModels = Read-ModelsJson $localModelsPath
$projModels = Read-ModelsJson $projModelsPath
$projLocalModels = Read-ModelsJson $projLocalModelsPath
$overrideDocs = @($localModels, $projModels, $projLocalModels)

function Get-ObjProp {
    param($Obj, [string]$Name)
    if ($null -ne $Obj -and $Obj.PSObject.Properties[$Name]) {
        return $Obj.PSObject.Properties[$Name].Value
    }
    return $null
}

$baseProfiles = Get-ObjProp $baseModels 'profiles'
$resolvedProfileName = ''
$layers = @()

function Get-MergedProfileLayers {
    param([string]$ProfileName, $BaseProfilesObj, $OverrideDocList)
    $chain = New-Object System.Collections.Generic.List[object]
    $seen = New-Object 'System.Collections.Generic.HashSet[string]'
    $curName = $ProfileName
    while ($true) {
        if (-not $seen.Add($curName)) {
            Fail "Cyclic 'extends' detected in profile '$ProfileName' ($curName)."
        }
        $perName = @()
        $baseEntry = Get-ObjProp $BaseProfilesObj $curName
        if ($null -ne $baseEntry) { $perName += $baseEntry }
        foreach ($doc in $OverrideDocList) {
            $docProfs = Get-ObjProp $doc 'profiles'
            $pObj = Get-ObjProp $docProfs $curName
            if ($null -ne $pObj) { $perName += $pObj }
        }
        if ($perName.Count -eq 0) {
            if ($curName -eq $ProfileName) {
                $availNames = New-Object 'System.Collections.Generic.HashSet[string]'
                if ($null -ne $BaseProfilesObj) {
                    foreach ($p in $BaseProfilesObj.PSObject.Properties.Name) { [void]$availNames.Add($p) }
                }
                foreach ($doc in $OverrideDocList) {
                    $dp = Get-ObjProp $doc 'profiles'
                    if ($null -ne $dp) {
                        foreach ($p in $dp.PSObject.Properties.Name) { [void]$availNames.Add($p) }
                    }
                }
                $avail = (@($availNames) | Sort-Object) -join ', '
                Fail "Unknown model profile '$ProfileName' (available: $avail)."
            }
            Fail "Profile '$curName' referenced by 'extends' was not found."
        }
        $chain.Add($perName)
        $parentName = ""
        foreach ($entry in $perName) {
            $ext = Get-ObjProp $entry 'extends'
            if ($null -ne $ext -and -not [string]::IsNullOrWhiteSpace([string]$ext)) {
                $parentName = ([string]$ext).Trim()
            }
        }
        if ([string]::IsNullOrWhiteSpace($parentName)) { break }
        $curName = $parentName
    }
    $flat = @()
    for ($i = $chain.Count - 1; $i -ge 0; $i--) {
        $flat += @($chain[$i])
    }
    return $flat
}

if ($null -ne $baseProfiles) {
    $requestedProfile = ([string](Get-ObjProp $baseModels 'active')).Trim()
    foreach ($doc in $overrideDocs) {
        $docActive = [string](Get-ObjProp $doc 'active')
        if (-not [string]::IsNullOrWhiteSpace($docActive)) { $requestedProfile = $docActive.Trim() }
    }
    if (-not [string]::IsNullOrWhiteSpace($env:DOTAGENTS_MODEL_PROFILE)) {
        $requestedProfile = $env:DOTAGENTS_MODEL_PROFILE.Trim()
    }
    if ($profileGiven) {
        $requestedProfile = $Profile.Trim()
    }

    $profileLayers = Get-MergedProfileLayers -ProfileName $requestedProfile -BaseProfilesObj $baseProfiles -OverrideDocList $overrideDocs
    $resolvedProfileName = $requestedProfile
    $layers = @($profileLayers) + @($overrideDocs)
}
else {
    if ($profileGiven) {
        Fail "models.json does not define named 'profiles'."
    }
    $layers = @($baseModels) + @($overrideDocs)
}

$configModel = "auto"
$configExecutorModel = ""
$forbidden = @()
$configVerify = ""
$runtimeHealthUrl = ""
$runtimeStartCmd = ""
foreach ($layer in $layers) {
    $w = Get-ObjProp $layer 'worker'
    if ($null -ne $w -and $w.PSObject.Properties['model']) {
        $configModel = if ($null -eq $w.model) { "" } else { [string]$w.model }
    }
    if ($null -ne $layer -and $layer.PSObject.Properties['executor']) {
        $ex = $layer.PSObject.Properties['executor'].Value
        if ($null -eq $ex) {
            $configExecutorModel = ""
        }
        elseif ($ex.PSObject.Properties['model']) {
            $configExecutorModel = if ($null -eq $ex.model) { "" } else { ([string]$ex.model).Trim() }
        }
    }
    if ($null -ne $layer -and $layer.PSObject.Properties['forbidden']) {
        $fVal = $layer.PSObject.Properties['forbidden'].Value
        $forbidden = if ($null -eq $fVal) { @() } else { @($fVal) }
    }
    $vVal = Get-ObjProp $layer 'verify'
    if ($null -ne $vVal -and -not [string]::IsNullOrWhiteSpace([string]$vVal)) {
        $configVerify = ([string]$vVal).Trim()
    }
    if ($null -ne $layer -and $layer.PSObject.Properties['runtime']) {
        $rtVal = $layer.PSObject.Properties['runtime'].Value
        if ($null -eq $rtVal) {
            $runtimeHealthUrl = ""
            $runtimeStartCmd = ""
        }
        else {
            $hu = Get-ObjProp $rtVal 'health_url'
            if ($null -ne $hu) { $runtimeHealthUrl = ([string]$hu).Trim() }
            $sc = Get-ObjProp $rtVal 'start_cmd'
            if ($null -ne $sc) { $runtimeStartCmd = ([string]$sc).Trim() }
        }
    }
}
if ([string]::IsNullOrWhiteSpace($VerifyCommand) -and -not [string]::IsNullOrWhiteSpace($configVerify)) {
    $VerifyCommand = $configVerify
}

if ($modelGiven) {
    $effectiveModel = $Model.Trim()
}
elseif (-not [string]::IsNullOrWhiteSpace($env:DOTAGENTS_WORKER_MODEL)) {
    $effectiveModel = $env:DOTAGENTS_WORKER_MODEL.Trim()
}
else {
    $effectiveModel = $configModel.Trim()
}

$isAuto = [string]::IsNullOrWhiteSpace($effectiveModel) -or ($effectiveModel -ieq "auto")
if (-not $isAuto) {
    foreach ($pat in $forbidden) {
        if ($null -eq $pat) { continue }
        $patText = [string]$pat
        if ([string]::IsNullOrWhiteSpace($patText)) { continue }
        try {
            if ($effectiveModel -imatch $patText) {
                Fail "Model '$effectiveModel' is forbidden (matches '$patText'). Update models.json / models.local.json or pass another -Model."
            }
        }
        catch {
            Fail "Invalid forbidden regex '$patText': $($_.Exception.Message)"
        }
    }
}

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
$standalonePrompt = 'Execute the instructions provided via stdin.'
if ($isAuto) {
    $displayModel = 'auto (opencode default)'
    $commandText = 'opencode run --auto --standalone "' + $standalonePrompt + '"'
}
else {
    $displayModel = $effectiveModel
    $commandText = 'opencode run -m "' + $effectiveModel + '" --auto --standalone "' + $standalonePrompt + '"'
}

if ($Loop) {
    $gitCmd = Get-Command git -ErrorAction SilentlyContinue
    $currentBranch = ""
    if ($null -ne $gitCmd) {
        $branchOut = & git -C $resolvedDir symbolic-ref --short HEAD 2>$null
        if ($LASTEXITCODE -ne 0 -or $null -eq $branchOut) {
            $branchOut = & git -C $resolvedDir rev-parse --abbrev-ref HEAD 2>$null
        }
        if ($LASTEXITCODE -eq 0 -and $null -ne $branchOut) {
            $currentBranch = ([string]($branchOut | Select-Object -First 1)).Trim()
        }
    }
    if ((-not $AllowMainBranch) -and ($currentBranch -ceq "main" -or $currentBranch -ceq "master")) {
        Fail "Refusing to run -Loop on branch '$currentBranch'. Switch to a dedicated branch/worktree or pass -AllowMainBranch."
    }
}

$currentDepth = 0
if (-not [string]::IsNullOrWhiteSpace($env:DOTAGENTS_DELEGATION_DEPTH)) {
    $parsedDepth = 0
    if ([int]::TryParse($env:DOTAGENTS_DELEGATION_DEPTH.Trim(), [ref]$parsedDepth) -and $parsedDepth -ge 0) {
        $currentDepth = $parsedDepth
    }
}
$maxDepth = 1
if (-not [string]::IsNullOrWhiteSpace($env:DOTAGENTS_MAX_DELEGATION_DEPTH)) {
    $parsedMax = 1
    if ([int]::TryParse($env:DOTAGENTS_MAX_DELEGATION_DEPTH.Trim(), [ref]$parsedMax) -and $parsedMax -ge 1) {
        $maxDepth = $parsedMax
    }
}
if ($currentDepth -ge $maxDepth) {
    Fail "Recursion guard: delegation depth ($currentDepth) reached max ($maxDepth). Leaf workers must execute directly."
}
$hasExecutor = -not [string]::IsNullOrWhiteSpace($configExecutorModel)
$nextDepth = $currentDepth + 1
$nextMaxDepth = if ($hasExecutor -and $currentDepth -eq 0) { 2 } else { [Math]::Min($maxDepth, $nextDepth) }

if ($DryRun) {
    Write-Host "Working directory: $resolvedDir"
    if (-not [string]::IsNullOrWhiteSpace($resolvedProfileName)) { Write-Host "Profile: $resolvedProfileName" }
    Write-Host "Model: $displayModel"
    if ($hasExecutor) { Write-Host "Executor: $configExecutorModel (1-hop Tier-2)" }
    Write-Host "Command: $commandText"
    if ($Loop) {
        Write-Host "Loop: enabled (max_iterations=$MaxIterations, max_failures=$MaxConsecutiveFailures)"
        if (-not [string]::IsNullOrWhiteSpace($VerifyCommand)) { Write-Host "Verify: $VerifyCommand" }
    }
    Write-Host ("Spec bytes: {0}" -f [System.Text.Encoding]::UTF8.GetByteCount($specText))
    exit 0
}
if ($null -eq (Get-Command opencode -ErrorAction SilentlyContinue)) { Fail "The 'opencode' command was not found on PATH." }

function Ensure-LocalRuntimeReady {
    param([string]$HealthUrl, [string]$StartCmd)
    if ([string]::IsNullOrWhiteSpace($StartCmd)) {
        return
    }
    if (-not [string]::IsNullOrWhiteSpace($HealthUrl)) {
        try {
            $null = Invoke-WebRequest -Uri $HealthUrl -UseBasicParsing -TimeoutSec 2 -ErrorAction Stop
            return
        }
        catch { }
    }
    $psExe = (Get-Process -Id $PID).Path
    $prevPath = $env:PATH
    $strataBin = if (-not [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) { Join-Path $env:LOCALAPPDATA "Strata\terminal\current\bin" } else { "" }
    try {
        if ($strataBin -and (Test-Path -LiteralPath $strataBin -PathType Container) -and ($env:PATH -notlike "*$strataBin*")) {
            $env:PATH = "$strataBin;$env:PATH"
        }
        Write-Host "Starting local runtime: $StartCmd"
        & $psExe -NoProfile -Command $StartCmd
        if ($LASTEXITCODE -ne 0) {
            Fail "Failed to auto-start local runtime (exit $LASTEXITCODE): $StartCmd"
        }
    }
    finally {
        $env:PATH = $prevPath
    }
}

Ensure-LocalRuntimeReady -HealthUrl $runtimeHealthUrl -StartCmd $runtimeStartCmd

function Invoke-OpenCodeOnce {
    param([string]$InputText, [bool]$Capture)
    $prevOutputEncoding = $OutputEncoding
    $prevDepth = $env:DOTAGENTS_DELEGATION_DEPTH
    $prevMaxDepth = $env:DOTAGENTS_MAX_DELEGATION_DEPTH
    $captured = ""
    $rc = 1
    try {
        $OutputEncoding = New-Object System.Text.UTF8Encoding($false)
        $env:DOTAGENTS_DELEGATION_DEPTH = [string]$nextDepth
        $env:DOTAGENTS_MAX_DELEGATION_DEPTH = [string]$nextMaxDepth
        if ($Capture) {
            $lines = @()
            if ($isAuto) {
                $lines = @($InputText | & opencode run --auto --standalone $standalonePrompt 2>&1)
            }
            else {
                $lines = @($InputText | & opencode run -m $effectiveModel --auto --standalone $standalonePrompt 2>&1)
            }
            $rc = if ($null -eq $LASTEXITCODE) { if ($?) { 0 } else { 1 } } else { [int]$LASTEXITCODE }
            $textLines = @($lines | ForEach-Object { $_.ToString() })
            foreach ($ln in $textLines) { Write-Host $ln }
            $captured = $textLines -join "`n"
        }
        else {
            if ($isAuto) {
                $InputText | & opencode run --auto --standalone $standalonePrompt
            }
            else {
                $InputText | & opencode run -m $effectiveModel --auto --standalone $standalonePrompt
            }
            $rc = if ($null -eq $LASTEXITCODE) { if ($?) { 0 } else { 1 } } else { [int]$LASTEXITCODE }
        }
    }
    finally {
        $OutputEncoding = $prevOutputEncoding
        if ($null -eq $prevDepth) { Remove-Item Env:DOTAGENTS_DELEGATION_DEPTH -ErrorAction SilentlyContinue } else { $env:DOTAGENTS_DELEGATION_DEPTH = $prevDepth }
        if ($null -eq $prevMaxDepth) { Remove-Item Env:DOTAGENTS_MAX_DELEGATION_DEPTH -ErrorAction SilentlyContinue } else { $env:DOTAGENTS_MAX_DELEGATION_DEPTH = $prevMaxDepth }
    }
    return @{ ExitCode = $rc; Output = $captured }
}

function Get-LoopStatus {
    param([string]$OutputText)
    $status = ""
    $reason = ""
    foreach ($line in ($OutputText -split "`r?`n")) {
        if ($line -match '^\s*LOOP_STATUS:\s*(DONE|CONTINUE|ESCALATE)(?:\s*:\s*(.*))?\s*$') {
            $status = $Matches[1].ToUpperInvariant()
            $reason = if ($Matches.Count -ge 3 -and $null -ne $Matches[2]) { $Matches[2].Trim() } else { "" }
        }
    }
    return @{ Status = $status; Reason = $reason }
}

function Build-LoopPrompt {
    param([int]$Iteration, [string]$LastFailure)
    $parts = New-Object System.Collections.Generic.List[string]
    $parts.Add("[Autonomous Recursive Loop - Iteration $Iteration / $MaxIterations]")
    $parts.Add("Complete the goal incrementally with clean, verifiable edits. Never git push, force-reset, or touch secrets/outside workspace.")
    $parts.Add("Update HANDOFF.md with current status and remaining work.")
    $parts.Add("End your final message with exactly one status line:")
    $parts.Add("  LOOP_STATUS: DONE              (only when all acceptance criteria are verified)")
    $parts.Add("  LOOP_STATUS: CONTINUE          (progress made, more subtasks remain)")
    $parts.Add("  LOOP_STATUS: ESCALATE: <why>   (architecture/public-API/DB/security/ambiguity needing Orchestrator review)")

    $gitCmd = Get-Command git -ErrorAction SilentlyContinue
    if ($null -ne $gitCmd) {
        $st = & git -C $resolvedDir status --short 2>$null
        $lg = & git -C $resolvedDir log -n 5 --oneline 2>$null
        if ($LASTEXITCODE -eq 0) {
            $stText = (@($st | Select-Object -First 20) -join "`n").Trim()
            $lgText = (@($lg) -join "`n").Trim()
            $parts.Add("`n[Workspace Git State]")
            if ($lgText) { $parts.Add("Recent commits:`n$lgText") }
            $parts.Add("Dirty files:`n" + $(if ($stText) { $stText } else { "(clean)" }))
        }
    }
    $handoffPath = Join-Path $resolvedDir "HANDOFF.md"
    if (Test-Path -LiteralPath $handoffPath -PathType Leaf) {
        $ho = [System.IO.File]::ReadAllText($handoffPath, [System.Text.Encoding]::UTF8)
        if ($ho.Length -gt 4000) { $ho = $ho.Substring(0, 4000) + "`n...[truncated]" }
        $parts.Add("`n[Current HANDOFF.md]`n$ho")
    }
    if (-not [string]::IsNullOrWhiteSpace($LastFailure)) {
        $lf = if ($LastFailure.Length -gt 3000) { $LastFailure.Substring($LastFailure.Length - 3000) } else { $LastFailure }
        $parts.Add("`n[Previous Iteration Failure Output - Fix This First]`n$lf")
    }
    $parts.Add("`n[Goal / Specification]`n$specText")
    return ($parts -join "`n")
}

$exitCode = 1
Push-Location $resolvedDir
try {
    if (-not $Loop) {
        $res = Invoke-OpenCodeOnce -InputText $specText -Capture $false
        $exitCode = $res.ExitCode
    }
    else {
        $psExe = (Get-Process -Id $PID).Path
        $consecutiveFailures = 0
        $lastFailure = ""
        $exitCode = 3
        for ($iter = 1; $iter -le $MaxIterations; $iter++) {
            Write-Host "=== Recursive Loop Iteration $iter / $MaxIterations ($displayModel) ==="
            $iterPrompt = Build-LoopPrompt -Iteration $iter -LastFailure $lastFailure
            $res = Invoke-OpenCodeOnce -InputText $iterPrompt -Capture $true
            $parsed = Get-LoopStatus -OutputText $res.Output

            if ($parsed.Status -eq "ESCALATE") {
                [Console]::Error.WriteLine("LOOP HARD STOP (ESCALATE for Orchestrator review): $($parsed.Reason)")
                $exitCode = 2
                break
            }

            $iterFailed = $false
            $failureDetail = ""
            if ($res.ExitCode -ne 0) {
                $iterFailed = $true
                $failureDetail = "Worker exited with code $($res.ExitCode).`n$($res.Output)"
            }
            elseif (-not [string]::IsNullOrWhiteSpace($VerifyCommand)) {
                Write-Host "--- Running verify command: $VerifyCommand ---"
                $vLines = @(& $psExe -NoProfile -Command $VerifyCommand 2>&1)
                $vRc = if ($null -eq $LASTEXITCODE) { if ($?) { 0 } else { 1 } } else { [int]$LASTEXITCODE }
                $vTextLines = @($vLines | ForEach-Object { $_.ToString() })
                foreach ($vl in $vTextLines) { Write-Host $vl }
                if ($vRc -ne 0) {
                    $iterFailed = $true
                    $failureDetail = "Verify command failed (exit $vRc): $VerifyCommand`n" + ($vTextLines -join "`n")
                }
            }

            if ($iterFailed) {
                $consecutiveFailures++
                $lastFailure = $failureDetail
                [Console]::Error.WriteLine("Iteration $iter failed ($consecutiveFailures / $MaxConsecutiveFailures consecutive failures).")
                if ($consecutiveFailures -ge $MaxConsecutiveFailures) {
                    [Console]::Error.WriteLine("LOOP HARD STOP: reached $MaxConsecutiveFailures consecutive failures. Review git diff and HANDOFF.md with Orchestrator.")
                    $exitCode = 2
                    break
                }
                continue
            }

            $consecutiveFailures = 0
            $lastFailure = ""
            if ($parsed.Status -eq "DONE") {
                Write-Host "=== Recursive Loop DONE at iteration $iter / $MaxIterations ==="
                $exitCode = 0
                break
            }
        }
        if ($exitCode -eq 3) {
            [Console]::Error.WriteLine("LOOP STOPPED: reached MaxIterations ($MaxIterations) without DONE. Review git diff and HANDOFF.md with Orchestrator.")
        }
    }
}
finally {
    Pop-Location
}

exit $exitCode
