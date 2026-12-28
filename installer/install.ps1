<#
.SYNOPSIS
  EXPERIMENTAL: installs Zoro for the current user (no administrator rights). Nobody has tried this
  version on a real Windows PC.

.DESCRIPTION
  1. Gets uv: a pinned release, verified by SHA-256 (or an existing uv.exe given with -Uv).
  2. Copies the app (pyproject.toml, uv.lock, src, README, licences) into the install folder.
  3. Runs uv sync --frozen: a uv-managed CPython 3.12.13 (its download is hash-checked by uv)
     and exactly the hash-locked packages in uv.lock. No other source is used.
  4. Creates a Start-menu entry (and, only with -StartAtLogin, a Startup entry).
  5. Registers an uninstaller under HKCU so Windows' "Apps" settings can remove Zoro.

  It grants nothing (rule 28): no folder, desktop app or write permission, no key, no setting.
  Playwright's Chromium and the voice models download on first use, each checked against a
  pinned SHA-256 (zoro-app; zoro-voice-setup). Updates never run by themselves (update.ps1).

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File installer\install.ps1 -Source .
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Source,
    [string]$InstallRoot = (Join-Path $env:LOCALAPPDATA 'Programs\Zoro'),
    [string]$Uv = '',
    [switch]$StartAtLogin,
    [string]$RegistryKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Zoro',
    [string]$StartMenu = (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'),
    [string]$Startup = (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Startup')
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 3

$UvVersion = '0.12.3'
$UvSha256 = 'b23350c79e8ad0192b8124af13a0f17e8d4e4549524785e1aef389ae5a06990e'
$UvUrl = "https://github.com/astral-sh/uv/releases/download/$UvVersion/uv-x86_64-pc-windows-msvc.zip"
$PythonVersion = 'cpython-3.12.13'
$AppFiles = @('pyproject.toml', 'uv.lock', 'README.md', 'src', 'docs\LICENSES.md')

function Test-Elevated {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    return (New-Object Security.Principal.WindowsPrincipal $identity).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Get-Sha256([string]$Path) {
    # .NET directly: Get-FileHash is missing when PowerShell 7 started this Windows PowerShell.
    $stream = [IO.File]::OpenRead((Resolve-Path -LiteralPath $Path).ProviderPath)
    try { $bytes = [Security.Cryptography.SHA256]::Create().ComputeHash($stream) }
    finally { $stream.Dispose() }
    return ([BitConverter]::ToString($bytes) -replace '-', '').ToLowerInvariant()
}

function New-Shortcut([string]$Path, [string]$Target, [string]$Icon, [string]$WorkDir) {
    $shell = New-Object -ComObject WScript.Shell
    $link = $shell.CreateShortcut($Path)
    $link.TargetPath = $Target
    $link.WorkingDirectory = $WorkDir
    $link.IconLocation = "$Icon,0"
    $link.Description = 'Zoro'
    $link.Save()
}

if (Test-Elevated) {
    throw 'Run this installer as yourself, not as administrator: Zoro installs per user.'
}
$Source = (Resolve-Path -LiteralPath $Source).Path
foreach ($file in $AppFiles) {
    if (-not (Test-Path -LiteralPath (Join-Path $Source $file))) {
        throw "Source is missing $file"
    }
}
New-Item -ItemType Directory -Force -Path $InstallRoot | Out-Null
$InstallRoot = (Resolve-Path -LiteralPath $InstallRoot).Path
$oldManifestPath = Join-Path $InstallRoot 'install.json'
if (Test-Path -LiteralPath $oldManifestPath) {
    $oldManifest = Get-Content -LiteralPath $oldManifestPath -Raw | ConvertFrom-Json
    $formatProperty = $oldManifest.PSObject.Properties['_format_version']
    if ($null -ne $formatProperty -and ($formatProperty.Value -isnot [int] -or $formatProperty.Value -ne 1)) {
        throw 'Unknown installation format; use a newer Zoro; nothing was changed.'
    }
    $backupDir = Join-Path $InstallRoot '.upgrade-backups'
    New-Item -ItemType Directory -Force -Path $backupDir | Out-Null
    $backupPath = Join-Path $backupDir ('install.json.' + [guid]::NewGuid().ToString('N') + '.bak')
    Copy-Item -LiteralPath $oldManifestPath -Destination $backupPath
    $backupStream = [IO.File]::Open($backupPath, 'Open', 'ReadWrite', 'None')
    try { $backupStream.Flush($true) } finally { $backupStream.Dispose() }
}

# 1. uv, pinned and verified.
if ($Uv) {
    $uvExe = (Resolve-Path -LiteralPath $Uv).Path
} else {
    $uvDir = Join-Path $InstallRoot 'uv'
    $uvExe = Join-Path $uvDir 'uv.exe'
    if (-not (Test-Path -LiteralPath $uvExe)) {
        $zip = Join-Path $env:TEMP ("zoro-uv-" + [guid]::NewGuid().ToString('N') + '.zip')
        try {
            [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
            Invoke-WebRequest -UseBasicParsing -Uri $UvUrl -OutFile $zip
            $actual = Get-Sha256 $zip
            if ($actual -ne $UvSha256) {
                throw "uv download does not match the pinned SHA-256 ($actual); nothing installed"
            }
            New-Item -ItemType Directory -Force -Path $uvDir | Out-Null
            Expand-Archive -LiteralPath $zip -DestinationPath $uvDir -Force
        } finally {
            Remove-Item -LiteralPath $zip -Force -ErrorAction SilentlyContinue
        }
    }
}

# 2. The app files.
$app = Join-Path $InstallRoot 'app'
if (Test-Path -LiteralPath $app) { Remove-Item -LiteralPath $app -Recurse -Force }
New-Item -ItemType Directory -Force -Path $app | Out-Null
foreach ($file in $AppFiles) {
    $target = Join-Path $app (Split-Path -Leaf $file)
    Copy-Item -LiteralPath (Join-Path $Source $file) -Destination $target -Recurse -Force
}
Get-ChildItem -LiteralPath $app -Recurse -Directory -Filter '__pycache__' |
    Remove-Item -Recurse -Force
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'uninstall.ps1') -Destination $InstallRoot -Force
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'update.ps1') -Destination $InstallRoot -Force
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'zoro.ico') -Destination $InstallRoot -Force

# 3. Python and the locked environment.
$env:UV_PYTHON_INSTALL_DIR = Join-Path $InstallRoot 'python'
$env:UV_PROJECT_ENVIRONMENT = Join-Path $InstallRoot 'venv'
$env:UV_PYTHON_PREFERENCE = 'only-managed'
& $uvExe sync --frozen --no-dev --no-editable --project $app --python $PythonVersion --quiet
if ($LASTEXITCODE -ne 0) { throw "uv sync failed ($LASTEXITCODE); see the messages above" }
$appExe = Join-Path $InstallRoot 'venv\Scripts\zoro-app.exe'
if (-not (Test-Path -LiteralPath $appExe)) { throw 'zoro-app was not installed' }

# 4. Shortcuts.
$icon = Join-Path $InstallRoot 'zoro.ico'
New-Item -ItemType Directory -Force -Path $StartMenu | Out-Null
$startLink = Join-Path $StartMenu 'Zoro.lnk'
New-Shortcut $startLink $appExe $icon $InstallRoot
$voiceLink = Join-Path $StartMenu 'Zoro - download voice models.lnk'
New-Shortcut $voiceLink (Join-Path $InstallRoot 'venv\Scripts\zoro-voice-setup.exe') $icon $InstallRoot
$loginLink = ''
if ($StartAtLogin) {
    New-Item -ItemType Directory -Force -Path $Startup | Out-Null
    $loginLink = Join-Path $Startup 'Zoro.lnk'
    New-Shortcut $loginLink $appExe $icon $InstallRoot
}

# 5. The uninstall entry and a record of what was created.
$version = (Select-String -LiteralPath (Join-Path $app 'pyproject.toml') -Pattern '^version = "(.+)"$').Matches[0].Groups[1].Value
$manifest = [ordered]@{
    _format_version = 1
    version = $version
    install_root = $InstallRoot
    uv = $uvExe
    uv_version = $UvVersion
    python = $PythonVersion
    shortcuts = @($startLink, $voiceLink) + @(if ($loginLink) { $loginLink })
    registry_key = $RegistryKey
    installed = (Get-Date).ToString('s')
}
$manifest | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $InstallRoot 'install.json') -Encoding UTF8
New-Item -Path $RegistryKey -Force | Out-Null
$uninstall = "powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$InstallRoot\uninstall.ps1`""
$values = @{
    DisplayName = 'Zoro'
    DisplayVersion = $version
    Publisher = 'Zoro'
    InstallLocation = $InstallRoot
    DisplayIcon = $icon
    UninstallString = $uninstall
    NoModify = 1
    NoRepair = 1
}
foreach ($name in $values.Keys) {
    $type = if ($values[$name] -is [int]) { 'DWord' } else { 'String' }
    New-ItemProperty -Path $RegistryKey -Name $name -Value $values[$name] -PropertyType $type -Force | Out-Null
}
Write-Output "Zoro $version (EXPERIMENTAL on Windows) installed in $InstallRoot. Open it from the Start menu."
