# Start Clarriva Hub on this laptop. Run by "Start Clarriva Hub.cmd" (double-click).
# The hub's data (database, question pictures, its own secret keys) lives in %LOCALAPPDATA%\Clarriva Hub, so
# updating or reinstalling the app never touches it.
param([int]$Port = 8000, [switch]$NoBrowser, [switch]$NoFirewall)
$ErrorActionPreference = 'Stop'
$Host.UI.RawUI.WindowTitle = 'Clarriva Hub'

$Data = Join-Path $env:LOCALAPPDATA 'Clarriva Hub'
New-Item -ItemType Directory -Force -Path $Data, (Join-Path $Data 'media') | Out-Null
$PidFile = Join-Path $Data 'hub.pid'

# Already running? Then just open the invigilator screen.
if (Test-Path $PidFile) {
    $old = Get-Process -Id ([int](Get-Content $PidFile)) -ErrorAction SilentlyContinue
    if ($old -and $old.ProcessName -like 'python*') {
        Write-Host 'Clarriva Hub is already running. Opening the invigilator screen.'
        if (-not $NoBrowser) { Start-Process "http://localhost:$Port/invigilator/" }
        Start-Sleep -Seconds 3
        exit 0
    }
    Remove-Item $PidFile -Force
}

# This laptop's own secret keys, made once and kept with the data.
$Secrets = Join-Path $Data 'hub.env'
if (-not (Test-Path $Secrets)) {
    # Random bytes from the operating system's secure generator (Get-Random is not safe for keys).
    function New-Secret {
        $bytes = New-Object byte[] 48
        $rng = [Security.Cryptography.RandomNumberGenerator]::Create(); $rng.GetBytes($bytes); $rng.Dispose()
        ([Convert]::ToBase64String($bytes)) -replace '[+/=]', 'x'
    }
    @("SECRET_KEY=$(New-Secret)", "LOOKUP_HASH_KEY=$(New-Secret)") | Set-Content -Encoding ascii $Secrets
}
foreach ($line in Get-Content $Secrets) {
    $name, $value = $line -split '=', 2
    if ($name) { Set-Item -Path "env:$name" -Value $value }
}

# Where the app's own files are. The installer (milestone 4) sets these; from a copy of the code they are found.
$App = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)          # backend\
# Installed: the installer's own Python sits beside the code ({app}\python). From a copy of the code: the venv.
$Bundled = Join-Path (Split-Path -Parent $App) 'python\python.exe'
$Python = if ($env:HUB_PYTHON) { $env:HUB_PYTHON } elseif (Test-Path $Bundled) { $Bundled } else { Join-Path $App 'venv\Scripts\python.exe' }
# Settings the installer was built with, such as Clarriva's address for the pairing page.
$Defaults = Join-Path $PSScriptRoot 'hub-defaults.env'
if (Test-Path $Defaults) {
    foreach ($line in Get-Content $Defaults) {
        $name, $value = $line -split '=', 2
        if ($name -and -not (Test-Path "env:$name")) { Set-Item -Path "env:$name" -Value $value }
    }
}
if (-not $env:HUB_WEB_DIR) { $env:HUB_WEB_DIR = Join-Path (Split-Path -Parent $App) 'web\.next-hub' }
if (-not (Test-Path $Python)) { Write-Host "Python was not found at $Python."; Read-Host 'Press Enter to close'; exit 1 }
if (-not (Test-Path (Join-Path $env:HUB_WEB_DIR 'index.html'))) {
    Write-Host "The hub's pages were not found at $($env:HUB_WEB_DIR)."; Read-Host 'Press Enter to close'; exit 1
}

# Other devices reach the hub only if Windows Firewall lets them. Offer to add the rule once (Windows asks).
if (-not $NoFirewall -and -not (Get-NetFirewallRule -DisplayName 'Clarriva Hub (exam Wi-Fi)' -ErrorAction SilentlyContinue)) {
    Write-Host 'Windows Firewall will block students until the hub is allowed through it.'
    $answer = Read-Host 'Allow phones and computers on this Wi-Fi to reach the hub now? (Y/N)'
    if ($answer -match '^[Yy]') { & (Join-Path $PSScriptRoot 'firewall-hub.ps1') -Port $Port }
}

$env:HUB_MODE = 'true'
$env:DEBUG = 'false'
$env:PYTHONUTF8 = '1'
$env:HUB_DB = Join-Path $Data 'hub.sqlite3'
$env:HUB_MEDIA_DIR = Join-Path $Data 'media'
$env:HUB_PID_FILE = $PidFile

# Open the invigilator screen once the hub answers (in the background, so this window shows the hub).
# Ask 127.0.0.1, not localhost: Windows PowerShell tries IPv6 (::1) first for localhost, which the hub does not
# listen on, and on some laptops that try hangs until it times out.
if (-not $NoBrowser) { Start-Job -ArgumentList $Port -ScriptBlock {
    param($Port)
    for ($i = 0; $i -lt 60; $i++) {
        try { Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 "http://127.0.0.1:$Port/api/hub/local/sync/" | Out-Null
              Start-Process "http://localhost:$Port/invigilator/"; return } catch { Start-Sleep -Seconds 1 }
    }
} | Out-Null }

& $Python (Join-Path $App 'manage.py') hub_serve --port $Port
Write-Host ''
Write-Host 'Clarriva Hub has stopped.'
Read-Host 'Press Enter to close'
