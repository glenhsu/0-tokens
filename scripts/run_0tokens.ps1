<#
.SYNOPSIS
  AI agent terminal helper for 0 Tokens desktop workflows (Windows).
.NOTES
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
    [switch]$Studio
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

$exe = Resolve-ZeroTokensExe
$engineDir = Resolve-ZeroTokensEngineDir
if (-not $exe -and -not $engineDir) {
    Write-Error "0-Tokens engine not found. Set ZERO_TOKENS_EXE (engine EXE, e.g. C:\Users\<YOUR_USER>\Desktop\0-Tokens-Portable\0-Tokens.exe) or ZERO_TOKENS_DIR (engine directory containing replay_actions.py), or install the engine first."
    exit 1
}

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
    $base = if ($exe) { Split-Path $exe -Parent } else { $engineDir }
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
