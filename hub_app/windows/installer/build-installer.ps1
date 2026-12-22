# Build "Clarriva Hub Setup.exe": one installer with its own Python, the hub's code and its built pages.
# Run on a build machine from backend\hub_app\windows\installer:
#     .\build-installer.ps1 [-CloudUrl https://api.example.com]
# It needs, on a Windows 64-bit build machine only (a school laptop needs none of them):
#   - Python 3.12 (64-bit) with pip, to fetch the packages for the bundled Python ("py -3.12")
#   - Node.js, to build the hub's pages (web\, HUB_EXPORT=1)
#   - Inno Setup 6 (ISCC.exe), to make the installer
# It downloads the official "embeddable" Python 3.12 zip from python.org and checks it against the MD5 that
# python.org publishes on the release page (the only hash it lists); the SHA-256 is printed for the record.
# For another Python version, pass -PythonVersion and -PythonMd5 from that release page.
param(
    [string]$PythonVersion = '3.12.10',
    [string]$PythonMd5 = 'fe8ef205f2e9c3ba44d0cf9954e1abd3',     # python.org, Python 3.12.10, embed-amd64.zip
    [string]$CloudUrl = '',
    [string]$Iscc = "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
    # Microsoft's small WebView2 installer (the app window's engine). Needed only on a laptop that lacks it.
    # Put MicrosoftEdgeWebview2Setup.exe in the build folder, or let this script fetch it from Microsoft.
    [switch]$SkipWebView2
)
$ErrorActionPreference = 'Stop'
$Here = $PSScriptRoot
$Backend = (Resolve-Path (Join-Path $Here '..\..\..')).Path
$Web = Join-Path (Split-Path -Parent $Backend) 'web'
$Build = Join-Path $Here 'build'
$Stage = Join-Path $Build 'stage'                     # becomes {app} on the school laptop
if (-not (Test-Path $Iscc)) {
    $perUser = Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe'           # Inno's per-user install
    if (Test-Path $perUser) { $Iscc = $perUser }
}
if (-not (Test-Path $Iscc)) { throw "Inno Setup was not found at $Iscc." }

Remove-Item -Recurse -Force $Stage -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force -Path $Stage | Out-Null

# 1. Python: the official embeddable zip, checked against the hash published on python.org.
$zipName = "python-$PythonVersion-embed-amd64.zip"
$zip = Join-Path $Build $zipName
if (-not (Test-Path $zip)) {
    Invoke-WebRequest -UseBasicParsing "https://www.python.org/ftp/python/$PythonVersion/$zipName" -OutFile $zip
}
$md5 = (Get-FileHash -Algorithm MD5 $zip).Hash
if ($md5 -ne $PythonMd5.ToUpper()) { Remove-Item $zip; throw "The Python download's MD5 is $md5, not python.org's. Not used." }
Write-Host "Python $PythonVersion checked (MD5 matches python.org). SHA-256: $((Get-FileHash -Algorithm SHA256 $zip).Hash)"
$Py = Join-Path $Stage 'python'
Expand-Archive $zip -DestinationPath $Py
# The embeddable Python reads its search path only from this file: add the packages and the hub's code.
$pth = Get-ChildItem $Py -Filter 'python3*._pth' | Select-Object -First 1
$zipLib = (Get-ChildItem $Py -Filter 'python3*.zip' | Select-Object -First 1).Name
@($zipLib, '.', 'Lib\site-packages', '..\app', 'import site') | Set-Content -Encoding ascii $pth.FullName

# 2. Packages: exact versions from requirements-hub.txt, for this same Windows 64-bit Python 3.12 (a few, such as
#    http-ece, ship only as source, so pip builds them here; they are plain Python).
$site = Join-Path $Py 'Lib\site-packages'
$ErrorActionPreference = 'Continue'                  # pip's warnings go to stderr too
& py -3.12 -m pip install --no-deps --no-cache-dir --disable-pip-version-check --target $site -r (Join-Path $Backend 'requirements-hub.txt')
if ($LASTEXITCODE) { throw 'Installing the packages failed.' }
$ErrorActionPreference = 'Stop'

# 3. The hub's code, without the developer's own files (databases, secrets, tests, virtual environment).
$App = Join-Path $Stage 'app'
robocopy $Backend $App /E /NFL /NDL /NJH /NJS /NP `
    /XD venv __pycache__ hub-media media docs build tests .git .github `
    /XF .env .env.* .git* .docker* .vercel* README.md *.sqlite3 *.log tests.py tests_*.py test_*.py seed_*.py gen_seed_sql.py clean_grades.py dedup_grades.py `
        count_subjects.py seed_locations.sql Dockerfile vercel.json | Out-Null
if ($LASTEXITCODE -ge 8) { throw 'Copying the code failed.' }
if ($CloudUrl) { "HUB_CLOUD_URL=$CloudUrl" | Set-Content -Encoding ascii (Join-Path $App 'hub_app\windows\hub-defaults.env') }

# 3b. "Clarriva Hub.exe": the small launcher with the Clarriva icon, built with the .NET compiler that ships with
#     Windows (no SDK needed). It starts the app with the window-less pythonw.exe.
$Csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path $Csc)) { throw 'The Windows .NET compiler (csc.exe) was not found.' }
& $Csc /nologo /target:winexe /optimize "/out:$(Join-Path $Stage 'Clarriva Hub.exe')" `
    "/win32icon:$(Join-Path $Backend 'hub_desktop\assets\clarriva.ico')" /reference:System.Windows.Forms.dll `
    (Join-Path $Backend 'hub_desktop\launcher\Launcher.cs')
if ($LASTEXITCODE) { throw 'Building Clarriva Hub.exe failed.' }

# 3c. WebView2 (the window's engine; already on every Windows 11 and almost every Windows 10). The installer runs
#     Microsoft's small installer only on a laptop that lacks it, inside its one administrator step.
$Redist = Join-Path $Stage 'redist'
New-Item -ItemType Directory -Force -Path $Redist | Out-Null
$wv2 = Join-Path $Build 'MicrosoftEdgeWebview2Setup.exe'
if (-not $SkipWebView2) {
    if (-not (Test-Path $wv2)) {
        Invoke-WebRequest -UseBasicParsing 'https://go.microsoft.com/fwlink/p/?LinkId=2124703' -OutFile $wv2
    }
    $sig = Get-AuthenticodeSignature $wv2
    if ($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Subject -notmatch 'Microsoft Corporation') {
        Remove-Item $wv2 -Force; throw 'The WebView2 installer is not signed by Microsoft. Not used.'
    }
    Copy-Item $wv2 $Redist
} else { Write-Warning 'Building WITHOUT the WebView2 installer: a laptop that lacks WebView2 will not get it.' }

# 4. The hub's pages.
Push-Location $Web
try {
    Remove-Item -Recurse -Force .next-hub -ErrorAction SilentlyContinue
    $env:HUB_EXPORT = '1'; $env:NEXT_PUBLIC_API_URL = '/api'
    # Windows PowerShell treats anything a program writes to stderr (Next's notices) as an error: judge by exit code.
    $ErrorActionPreference = 'Continue'
    npx next build --no-lint 2>&1 | Out-Host
    if ($LASTEXITCODE) { throw 'Building the pages failed.' }
} finally {
    $ErrorActionPreference = 'Stop'
    Remove-Item env:HUB_EXPORT, env:NEXT_PUBLIC_API_URL -ErrorAction SilentlyContinue; Pop-Location
}
robocopy (Join-Path $Web '.next-hub') (Join-Path $Stage 'web\.next-hub') /E /NFL /NDL /NJH /NJS /NP | Out-Null

# 5. A quick check that the bundled Python can load the hub, then the installer.
& (Join-Path $Py 'python.exe') -c "import django, waitress, rest_framework, cryptography; print('bundled Python OK')"
if ($LASTEXITCODE) { throw 'The bundled Python could not load the hub packages.' }
& $Iscc "/DStage=$Stage" "/O$Build" (Join-Path $Here 'clarriva-hub.iss')
if ($LASTEXITCODE) { throw 'Inno Setup failed.' }
Write-Host "Done: $(Join-Path $Build 'Clarriva Hub Setup.exe')"
