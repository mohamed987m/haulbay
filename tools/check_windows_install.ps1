<#
Install, check and uninstall the built Haulbay installer silently.
The CI Windows job runs it; on a real Windows account it makes and then
removes the real Haulbay entries, so run it only where Haulbay is NOT in use.

    powershell -ExecutionPolicy Bypass -File tools\check_windows_install.ps1 dist\Haulbay-<version>-setup.exe

Machine-wide (T21): run it from an elevated PowerShell (the CI runner is
one). Checks: installs into Program Files, haulbay.exe --version, the
installer's HKLM Firefox key and the manifest in the program folder, the
"Haulbay start" task, a hello through haulbay-host.exe to the running app
(pipe), then a silent uninstall leaves no key, task, Run value or program
file. Exit 0 only when every check passed.
#>
param([Parameter(Mandatory = $true)][string]$Setup)
$ErrorActionPreference = "Stop"
# a 32-bit PowerShell sees Program Files (x86) and the WOW64 registry view
if (-not [Environment]::Is64BitProcess) { throw "Run this from a 64-bit PowerShell." }
$root = Split-Path -Parent $PSScriptRoot
$app = Join-Path $env:ProgramFiles "Haulbay"
$key = "HKLM:\SOFTWARE\Mozilla\NativeMessagingHosts\haulbay"
$run = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
$failed = 0
function Check([string]$what, [bool]$ok) {
    if ($ok) { Write-Host "PASS  $what" } else { Write-Host "FAIL  $what"; $script:failed++ }
}
function TaskExists([string]$name) {
    # PowerShell 5.1 would stop the script on schtasks' "not found" text under "Stop"
    $ErrorActionPreference = "Continue"
    & schtasks.exe /Query /TN $name *> $null
    return $LASTEXITCODE -eq 0
}

Start-Process -Wait -FilePath $Setup -ArgumentList "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/LOG=`"$env:TEMP\haulbay-setup.log`""
Check "installed in Program Files" (Test-Path (Join-Path $app "haulbay.exe"))
Check "the host program is there" (Test-Path (Join-Path $app "haulbay-host.exe"))
$version = (& (Join-Path $app "haulbay.exe") --version | Out-String).Trim()
Check "haulbay --version ($version)" ($version -match "\d+\.\d+\.\d+")
Check "Firefox key exists" (Test-Path $key)
$manifest = if (Test-Path $key) { (Get-ItemProperty $key)."(default)" } else { "" }
Check "manifest file exists in the program folder" ($manifest -and (Test-Path $manifest) -and $manifest.StartsWith($app))
Check "the Haulbay start task exists" (TaskExists "Haulbay start")

$env:QT_QPA_PLATFORM = "offscreen"
# the app and the host share throw-away folders (the pipe's name comes from them),
# so the check leaves no settings in the real profile
$realAPPDATA, $realLOCALAPPDATA = $env:APPDATA, $env:LOCALAPPDATA
$scratch = Join-Path ([IO.Path]::GetTempPath()) ("haulbay-check-" + [guid]::NewGuid())
$env:APPDATA = New-Item -ItemType Directory -Path (Join-Path $scratch "Roaming") | ForEach-Object FullName
$env:LOCALAPPDATA = New-Item -ItemType Directory -Path (Join-Path $scratch "Local") | ForEach-Object FullName
$appProc = Start-Process -PassThru -FilePath (Join-Path $app "haulbay.exe") -ArgumentList "--no-ui"
Start-Sleep -Seconds 8
# the repository's .venv on a developer's Windows; the job's Python on CI
$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) { $python = "python" }
& $python (Join-Path $root "tools\host_hello.py") (Join-Path $app "haulbay-host.exe")
Check "the host reached the app through the pipe (welcome)" ($LASTEXITCODE -eq 0)
Stop-Process -Id $appProc.Id -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 2
# a host left running from the program folder, as Firefox keeps it
# (linked to a private stand-in app, never the real one); the uninstall must end it.
# Its result is read from its output: a program ended by the uninstall exits 0 too.
$holdLog = Join-Path $scratch "hold.txt"
$hold = Start-Process -PassThru -NoNewWindow -FilePath $python -RedirectStandardOutput $holdLog -ArgumentList `
    ('"' + (Join-Path $root "tools\host_hello.py") + '"'), "--hold", ('"' + (Join-Path $app "haulbay-host.exe") + '"')
$null = $hold.Handle          # PowerShell 5.1 forgets the exit of a process whose handle was never read
# wait (at most 30 s) until the host is linked up; it must still run when the uninstall starts
$deadline = (Get-Date).AddSeconds(30)
while (-not ((Get-Content $holdLog -ErrorAction SilentlyContinue) -match "holding the host") -and
       -not $hold.HasExited -and (Get-Date) -lt $deadline) { Start-Sleep -Milliseconds 500 }
Check "the host is held running before the uninstall" (-not $hold.HasExited -and
       ((Get-Content $holdLog -ErrorAction SilentlyContinue) -match "holding the host"))
# the real folders back: the uninstaller's --unregister refuses the real start task in a sandbox
$env:APPDATA = $realAPPDATA
$env:LOCALAPPDATA = $realLOCALAPPDATA

$uninstaller = Join-Path $app "unins000.exe"
Start-Process -Wait -FilePath $uninstaller -ArgumentList "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"
# the uninstaller runs on as a copy of itself in TEMP: wait until the program is gone (at most 120 s)
$deadline = (Get-Date).AddSeconds(120)
while ((Test-Path (Join-Path $app "haulbay.exe")) -and (Get-Date) -lt $deadline) { Start-Sleep -Seconds 1 }
Start-Sleep -Seconds 2
$null = $hold.WaitForExit(30000)
Check "the uninstall ended the host left running (as Firefox keeps it)" ($hold.HasExited -and ((Get-Content $holdLog -ErrorAction SilentlyContinue) -contains "the host was ended"))
if (-not $hold.HasExited) { Stop-Process -Id $hold.Id -Force -ErrorAction SilentlyContinue }
Remove-Item -Recurse -Force $scratch -ErrorAction SilentlyContinue
Check "no Firefox key left" (-not (Test-Path $key))
Check "no manifest left" (-not ($manifest -and (Test-Path $manifest)))
Check "no Haulbay start task left" (-not (TaskExists "Haulbay start"))
Check "no Haulbay schedule task left" (-not (TaskExists "Haulbay schedule"))
Check "no Run value left" (-not ((Get-ItemProperty $run -ErrorAction SilentlyContinue).PSObject.Properties.Name -contains "Haulbay"))
Check "no program file left" (-not (Test-Path (Join-Path $app "haulbay.exe")))

if ($failed) { Write-Host "RESULT: FAIL ($failed)"; exit 1 }
Write-Host "RESULT: PASS"
