<#
Build the Haulbay installer for Windows. The CI Windows job
runs exactly this; it also runs by hand on Windows from the repository root:

    powershell -ExecutionPolicy Bypass -File tools\build_windows.ps1

Steps: a build venv (.build-venv) with the hashed build tools
(packaging\requirements-build-windows.txt), PyInstaller on
packaging\haulbay.spec (dist\haulbay), the licence texts beside the
programs (packaging\collect_licenses.py), Inno Setup 6 on
packaging\windows\haulbay.iss (dist\Haulbay-<version>-setup.exe + .sha256).
-Compile writes the hashed Windows list from packaging\requirements-build.in
first (PyInstaller has Windows-only dependencies, so the Linux list does not
fit). -SkipFreeze reuses dist\haulbay. -Sign needs HAULBAY_SIGN_COMMAND (an
Inno Setup sign-tool command line); unsigned is the default (decision A17-3).
#>
param([switch]$Compile, [switch]$SkipFreeze, [switch]$Sign)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$venv = Join-Path $root ".build-venv"
$py = Join-Path $venv "Scripts\python.exe"
if (-not (Test-Path $py)) {
    python -m venv $venv
    if ($LASTEXITCODE -ne 0) { throw "Python 3.12 is needed (python -m venv failed)." }
}
$version = (& $py -c "import app; print(app.__version__)").Trim()
Write-Host "Haulbay $version"

# pip's and PyInstaller's caches stay in the build folder
$env:PIP_CACHE_DIR = Join-Path $venv "pip-cache"
$env:PYINSTALLER_CONFIG_DIR = Join-Path $venv "pyinstaller"
$requirements = "packaging\requirements-build-windows.txt"
$source = Join-Path $root "dist\haulbay"

if ($Compile) {
    # shortcut: pip-tools itself is not pinned; it only writes the list, which is then reviewed and committed
    & $py -m pip install --disable-pip-version-check pip-tools
    if ($LASTEXITCODE -ne 0) { throw "pip install of pip-tools failed." }
    & $py -m piptools compile --generate-hashes --allow-unsafe --strip-extras --no-header `
        -o $requirements packaging\requirements-build.in
    if ($LASTEXITCODE -ne 0) { throw "pip-compile failed." }
}
if (-not $SkipFreeze) {
    if (-not (Test-Path $requirements)) {
        throw "$requirements is missing: run this script once with -Compile on Windows, then commit the file."
    }
    & $py -m pip install --disable-pip-version-check --require-hashes --no-deps -r $requirements
    if ($LASTEXITCODE -ne 0) { throw "pip install of the build tools failed." }
    & $py -m PyInstaller --noconfirm --clean packaging\haulbay.spec
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed." }
    & $py packaging\collect_licenses.py $source
    if ($LASTEXITCODE -ne 0) { throw "A bundled part has no licence text (packaging\collect_licenses.py)." }
}
foreach ($exe in "haulbay.exe", "haulbay-host.exe") {
    if (-not (Test-Path (Join-Path $source $exe))) { throw "dist\haulbay\$exe is missing." }
}

# the runner image and a normal install put ISCC in different places: look, never assume
$iscc = (Get-Command ISCC.exe -ErrorAction SilentlyContinue).Source
if (-not $iscc) {
    foreach ($p in "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
                   "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
                   "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe") {
        if ($p -and (Test-Path $p)) { $iscc = $p; break }
    }
}
if (-not $iscc) { throw "Inno Setup 6 is not installed (ISCC.exe not found)." }

$isccArgs = @("/DAppVersion=$version", "/DSourceDir=$source", "/O$(Join-Path $root 'dist')")
if ($Sign) {
    # the sign command holds quotes: use pwsh 7.3 or later (Windows PowerShell 5.1 mangles them)
    if (-not $env:HAULBAY_SIGN_COMMAND) { throw "-Sign needs HAULBAY_SIGN_COMMAND." }
    $isccArgs += "/DSIGN", "/Shaulbaysign=$env:HAULBAY_SIGN_COMMAND"
}
& $iscc @isccArgs "packaging\windows\haulbay.iss"
if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed ($LASTEXITCODE)." }

$setup = Join-Path $root "dist\Haulbay-$version-setup.exe"
$hash = (Get-FileHash $setup -Algorithm SHA256).Hash.ToLower()
"$hash  Haulbay-$version-setup.exe" | Set-Content -Encoding ascii "$setup.sha256"
Write-Host "Installer: dist\Haulbay-$version-setup.exe"
Write-Host "SHA-256:   $hash"
