<#
.SYNOPSIS
  AI agent terminal helper for 0 Tokens desktop workflows (Windows, v3.2).
.NOTES
  Version: v3.2 (adds Preflight coordinate gate via scripts/coord_convert.py --check-workflow before replay)
  Engine discovery (first match wins):
    EXE form (preferred on Windows):
      1. $env:ZERO_TOKENS_EXE — set this to your engine EXE (recommended)
      2. %USERPROFILE%\Desktop\0-Tokens-Portable\0-Tokens.exe — default install location
      3. ..\..\..\0-Tokens-Portable\0-Tokens.exe relative to this script (skill installed inside the engine tree)
    Python engine directory (fallback, mirrors the macOS helper):
      4. $env:ZERO_TOKENS_DIR — engine directory containing replay_actions.py
      5. %USERPROFILE%\0-Tokens-Mac-Hermes
      6. ..\..\.. relative to this script
  If neither form is found, the script errors out instead of guessing.
.EXAMPLE
  .\run_0tokens.ps1 -List
  .\run_0tokens.ps1 -Workflow "Gemini 查詢" -Vars @("query=今天台北天氣")
#>
param(
    [switch]$List,
    [string]$Workflow = "",
    [string[]]$Vars = @(),
    [switch]$Studio,
    [string]$Profile = "",
    [switch]$SkipPreflight
)

$ErrorActionPreference = "Stop"

function Resolve-ZeroTokensExe {
    $candidates = @(
        $env:ZERO_TOKENS_EXE,
        (Join-Path $env:USERPROFILE "Desktop\0-Tokens-Portable\0-Tokens.exe"),
        (Join-Path $PSScriptRoot "..\..\..\0-Tokens-Portable\0-Tokens.exe")
    )
    foreach ($c in $candidates) {
        if ($c -and (Test-Path -LiteralPath $c -PathType Leaf)) {
            return (Resolve-Path -LiteralPath $c).ProviderPath
        }
    }
    return $null
}

function Resolve-ZeroTokensEngineDir {
    $candidates = @(
        $env:ZERO_TOKENS_DIR,
        (Join-Path $env:USERPROFILE "0-Tokens-Mac-Hermes"),
        (Join-Path $PSScriptRoot "..\..\..")
    )
    foreach ($c in $candidates) {
        if ($c -and (Test-Path -LiteralPath (Join-Path $c "replay_actions.py") -PathType Leaf)) {
            return (Resolve-Path -LiteralPath $c).ProviderPath
        }
    }
    return $null
}

function Resolve-WorkflowJsonPath {
    param(
        [string]$NameOrPath,
        [string]$BaseDir
    )
    if ($NameOrPath -and (Test-Path -LiteralPath $NameOrPath -PathType Leaf)) {
        return (Resolve-Path -LiteralPath $NameOrPath).ProviderPath
    }
    $wfDir = Join-Path $BaseDir "saved_workflows"
    if (-not (Test-Path -LiteralPath $wfDir -PathType Container)) {
        return $null
    }
    $directCandidates = @(
        (Join-Path $wfDir $NameOrPath),
        (Join-Path $wfDir "$NameOrPath.json"),
        (Join-Path $wfDir "$($NameOrPath -replace ' ', '_').json")
    )
    foreach ($cand in $directCandidates) {
        if (Test-Path -LiteralPath $cand -PathType Leaf) {
            return (Resolve-Path -LiteralPath $cand).ProviderPath
        }
    }
    foreach ($f in (Get-ChildItem -LiteralPath $wfDir -Filter "*.json")) {
        try {
            $d = Get-Content -LiteralPath $f.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($d.name -eq $NameOrPath -or $f.BaseName -eq $NameOrPath) {
                return $f.FullName
            }
        } catch {}
    }
    return $null
}

$exe = Resolve-ZeroTokensExe
$engineDir = Resolve-ZeroTokensEngineDir
if (-not $exe -and -not $engineDir) {
    Write-Error "0-Tokens engine not found. Set ZERO_TOKENS_EXE (engine EXE, e.g. C:\Users\<YOUR_USER>\Desktop\0-Tokens-Portable\0-Tokens.exe) or ZERO_TOKENS_DIR (engine directory containing replay_actions.py), or install the engine first."
    exit 1
}

$base = if ($exe) { Split-Path $exe -Parent } else { $engineDir }

if ($Studio) {
    if ($exe) {
        Start-Process -FilePath $exe
    } else {
        Start-Process -FilePath "python" -ArgumentList @((Join-Path $engineDir "app.py"))
    }
    Write-Output '{"ok": true, "message": "0 Tokens Studio launched"}'
    exit 0
}

if ($List) {
    $wfDir = Join-Path $base "saved_workflows"
    $items = @()
    if (Test-Path -LiteralPath $wfDir -PathType Container) {
        Get-ChildItem -LiteralPath $wfDir -Filter "*.json" | Sort-Object Name | ForEach-Object {
            try {
                $d = Get-Content -LiteralPath $_.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
                $pol = if ($d.ai_edit_policy) { $d.ai_edit_policy } else { "human_only" }
                $vnames = @()
                if ($d.variables) { $vnames = @($d.variables | ForEach-Object { $_.name }) }
                $items += [PSCustomObject]@{
                    name           = if ($d.name) { $d.name } else { $_.BaseName }
                    filename       = $_.Name
                    ai_edit_policy = $pol
                    step_count     = if ($d.actions) { $d.actions.Count } else { 0 }
                    variables      = $vnames
                }
            } catch {}
        }
    }
    @{ workflows = $items } | ConvertTo-Json -Depth 5
    exit 0
}

if (-not $Workflow) {
    Write-Error "Please pass -List, -Studio, or -Workflow '<name>'."
    exit 1
}

# Preflight 擋關（v3.2）：重播前以 coord_convert.py --check-workflow 比對固定 profile，不一致即中止
$coordScript = Join-Path $PSScriptRoot "coord_convert.py"
$wfJsonPath = Resolve-WorkflowJsonPath -NameOrPath $Workflow -BaseDir $base
if (-not $SkipPreflight -and (Test-Path -LiteralPath $coordScript -PathType Leaf) -and $wfJsonPath) {
    $checkArgs = @($coordScript, "--check-workflow", $wfJsonPath)
    if ($Profile) {
        $checkArgs += "--profile"
        $checkArgs += $Profile
    }
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $checkOut = & python @checkArgs
    $checkCode = $LASTEXITCODE
    $ErrorActionPreference = $prevEap
    if ($checkCode -ne 0) {
        if ($checkOut) {
            Write-Output ($checkOut -join [Environment]::NewLine)
        }
        [Console]::Error.WriteLine("Preflight 座標檢查未通過（exit $checkCode），已中止重播：$wfJsonPath")
        exit $checkCode
    }
}

$cliArgs = @()
if ($exe) {
    $cliArgs += "--replay"
    $cliArgs += $Workflow
} else {
    $cliArgs += (Join-Path $engineDir "replay_actions.py")
    $cliArgs += $Workflow
}
foreach ($pair in $Vars) {
    $cliArgs += "--var"
    $cliArgs += $pair
}
$cliArgs += "--json"

if ($exe) {
    & $exe @cliArgs
} else {
    & python @cliArgs
}
exit $LASTEXITCODE
