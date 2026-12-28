<#
.SYNOPSIS
  Opt-in, verified update (rule 28). Zoro never checks for or installs updates by itself.

.DESCRIPTION
  The person downloads a release archive and its published SHA-256 (from the download page),
  then runs this script. The archive is used only if its SHA-256 matches exactly; then the
  same steps as install.ps1 run with the extracted source. Settings, keys, models and the undo
  journal are kept. Nothing is changed when the hash differs.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File update.ps1 -Archive zoro-0.65.0.zip -Sha256 <hex>
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Archive,
    [Parameter(Mandatory = $true)][ValidatePattern('^[0-9a-fA-F]{64}$')][string]$Sha256,
    [string]$InstallRoot = ''
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 3

# .NET directly: Get-FileHash is missing when PowerShell 7 started this Windows PowerShell.
$stream = [IO.File]::OpenRead((Resolve-Path -LiteralPath $Archive).ProviderPath)
try { $bytes = [Security.Cryptography.SHA256]::Create().ComputeHash($stream) }
finally { $stream.Dispose() }
$actual = ([BitConverter]::ToString($bytes) -replace '-', '').ToLowerInvariant()
if ($actual -ne $Sha256.ToLowerInvariant()) {
    throw "The archive's SHA-256 is $actual, not the published value; nothing was changed."
}
# Windows PowerShell 5.1 leaves $PSScriptRoot empty in param() defaults; the body has it.
if (-not $InstallRoot) { $InstallRoot = $PSScriptRoot }
$manifestPath = Join-Path $InstallRoot 'install.json'
if (-not (Test-Path -LiteralPath $manifestPath)) {
    throw "Not a Zoro install folder (no install.json): $InstallRoot; nothing was changed."
}
$manifest = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
$formatProperty = $manifest.PSObject.Properties['_format_version']
if ($null -ne $formatProperty -and ($formatProperty.Value -isnot [int] -or $formatProperty.Value -ne 1)) {
    throw 'Unknown installation format; use a newer Zoro; nothing was changed.'
}
$work = Join-Path $env:TEMP ("zoro-update-" + [guid]::NewGuid().ToString('N'))
try {
    Expand-Archive -LiteralPath $Archive -DestinationPath $work
    $source = Get-ChildItem -LiteralPath $work -Directory | Select-Object -First 1
    $root = if (Test-Path -LiteralPath (Join-Path $work 'pyproject.toml')) { $work } else { $source.FullName }
    $installer = Join-Path $root 'installer\install.ps1'
    $manifest = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
    $login = @($manifest.shortcuts) | Where-Object { $_ -like '*\Startup\*' }
    & $installer -Source $root -InstallRoot $InstallRoot -Uv $manifest.uv -StartAtLogin:([bool]$login)
} finally {
    Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
}
