<#
.SYNOPSIS
  Removes Zoro for the current user. Stored keys, downloaded models and Zoro's data are removed
  only when ticked (-RemoveKeys, -RemoveModels, -RemoveData) or answered yes when asked.

.DESCRIPTION
  Always removed: the install folder (app, Python, environment, uv), the Start-menu and Startup
  entries listed in install.json, and the uninstall registry entry.
  -RemoveKeys   : Zoro's entries in Windows Credential Manager (zoro-models purge).
  -RemoveModels : voice models and the browser in %LOCALAPPDATA%\Zoro (models, browsers).
  -RemoveData   : all of %LOCALAPPDATA%\Zoro (settings, undo journal, app list, artifacts).
  Without -Quiet, each unticked choice is asked once; the default answer is no.
#>
[CmdletBinding()]
param(
    [string]$InstallRoot = '',
    [string]$DataRoot = (Join-Path $env:LOCALAPPDATA 'Zoro'),
    [switch]$RemoveKeys,
    [switch]$RemoveModels,
    [switch]$RemoveData,
    [switch]$Quiet
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 3

function Confirm-Choice([string]$Question) {
    if ($Quiet) { return $false }
    $answer = Read-Host "$Question [y/N]"
    return $answer -match '^(y|yes)$'
}

# Windows PowerShell 5.1 leaves $PSScriptRoot empty in param() defaults; the body has it.
if (-not $InstallRoot) { $InstallRoot = $PSScriptRoot }
$InstallRoot = (Resolve-Path -LiteralPath $InstallRoot).Path
$manifestPath = Join-Path $InstallRoot 'install.json'
if (-not (Test-Path -LiteralPath $manifestPath)) {
    throw "Not a Zoro install folder (no install.json): $InstallRoot"
}
$manifest = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
$formatProperty = $manifest.PSObject.Properties['_format_version']
if ($null -ne $formatProperty -and ($formatProperty.Value -isnot [int] -or $formatProperty.Value -ne 1)) {
    throw 'Unknown installation format; use a newer Zoro; nothing was changed.'
}
$running = Get-Process -ErrorAction SilentlyContinue | Where-Object {
    $_.Path -and $_.Path.StartsWith($InstallRoot, [StringComparison]::OrdinalIgnoreCase)
}
if ($running) { throw 'Zoro is running. Quit it first, then uninstall.' }

if (-not $RemoveKeys) { $RemoveKeys = Confirm-Choice 'Also remove your stored API keys?' }
if (-not $RemoveData -and -not $RemoveModels) {
    $RemoveModels = Confirm-Choice 'Also remove downloaded voice models and the browser?'
}
if (-not $RemoveData) {
    $RemoveData = Confirm-Choice 'Also remove settings, undo history and other Zoro data?'
}

if ($RemoveKeys) {
    $models = Join-Path $InstallRoot 'venv\Scripts\zoro-models.exe'
    & $models purge
    if ($LASTEXITCODE -ne 0) { throw 'Stored keys could not be removed; nothing else was removed' }
}

foreach ($link in @($manifest.shortcuts)) {
    if ($link -and (Test-Path -LiteralPath $link)) { Remove-Item -LiteralPath $link -Force }
}
if ($manifest.registry_key -and (Test-Path -LiteralPath $manifest.registry_key)) {
    Remove-Item -LiteralPath $manifest.registry_key -Recurse -Force
}
if ($RemoveData) {
    if (Test-Path -LiteralPath $DataRoot) { Remove-Item -LiteralPath $DataRoot -Recurse -Force }
} elseif ($RemoveModels) {
    foreach ($name in @('models', 'browsers')) {
        $path = Join-Path $DataRoot $name
        if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path -Recurse -Force }
    }
}
Set-Location -LiteralPath $env:TEMP
Remove-Item -LiteralPath $InstallRoot -Recurse -Force
Write-Output 'Zoro was removed.'
