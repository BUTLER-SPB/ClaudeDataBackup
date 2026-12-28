<#
  ClaudeDataBackup (BUTLER-SPB fork) - one-line installer for Windows, no admin rights.

  Install / update (run in PowerShell):
    irm https://raw.githubusercontent.com/BUTLER-SPB/ClaudeDataBackup/main/scripts/install.ps1 | iex

  What it does:
    1. downloads everything the app needs into %LOCALAPPDATA%\ClaudeDataBackup:
       uv (package manager), Python 3.12, the app from GitHub, its packages;
    2. checks that the new version starts, otherwise puts the previous one back;
    3. installs Microsoft WebView2 if this PC does not have it;
    4. creates "Claude Backup" shortcuts (Start menu + Desktop) and starts the app.
  Nothing has to be installed beforehand, and nothing outside is relied upon.
  Re-running the same line updates the app. Backups and settings are kept.

  Options (when running the file directly):
    -Ref <branch>   install another branch (default: main)
    -Bundle <zip>   take Python and all packages from this file, no internet
                    (ClaudeBackup-Setup.exe works this way, see installer\)
    -NoLaunch       do not start the app after install
    -Uninstall      remove app, shortcuts and the daily task (backups are kept)

  This file is intentionally ASCII-only: it must work both via "irm | iex"
  and via "powershell -File" on Windows PowerShell 5.1.
#>
param(
    [string]$Ref = $(if ($env:CDB_REF) { $env:CDB_REF } else { "main" }),
    [string]$Repo = "BUTLER-SPB/ClaudeDataBackup",
    [string]$SourceDir = "",
    [string]$Bundle = "",
    [switch]$NoLaunch,
    [switch]$Uninstall
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

# Paths printed by uv and python ("uv python find", the icon path) are read
# back by PowerShell, which decodes native output with the console code page
# (cp866 on a Russian Windows). uv prints UTF-8, so a profile path with
# non-ASCII letters (C:\Users\<Cyrillic name>) came back garbled and
# "Python 3.12 not found after install" was thrown. Read it as UTF-8 and make
# python print UTF-8 too. Both settings live only in this PowerShell session.
try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false } catch { }
$env:PYTHONUTF8 = "1"

# Started from PowerShell 7, Windows PowerShell 5.1 inherits its module path and
# then cannot load its own modules ("Get-ExecutionPolicy ... could not be loaded").
if ($PSVersionTable.PSEdition -ne "Core") { $env:PSModulePath = "$PSHOME\Modules;$env:PSModulePath" }

$Base     = Join-Path $env:LOCALAPPDATA "ClaudeDataBackup"
$AppDir   = Join-Path $Base "app"
$VenvDir  = Join-Path $Base "venv"
$OldVenv  = Join-Path $Base "venv.old"
$UvDir    = Join-Path $Base "uv"
$PyHome   = Join-Path $Base "python"
$Py       = Join-Path $VenvDir "Scripts\python.exe"
# GUI-subsystem launchers (no console window). Note: venv\Scripts\pythonw.exe
# created by uv is a console launcher, so it is not used here.
$AppExe   = Join-Path $VenvDir "Scripts\claude-backup.exe"
$RunExe   = Join-Path $VenvDir "Scripts\claude-backup-run.exe"
$TaskName = "ClaudeDataBackup Incremental"
$LinkName = "Claude Backup.lnk"
$StartLnk = Join-Path ([Environment]::GetFolderPath("Programs")) $LinkName
$DeskLnk  = Join-Path ([Environment]::GetFolderPath("Desktop")) $LinkName

function Step($m) { Write-Host "[ClaudeBackup] $m" -ForegroundColor Cyan }

# A running app keeps its files locked, so an update or removal would fail.
# Only programs started from our own folder are stopped.
function Stop-App {
    $prefix = $Base + "\"
    $found = @(Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.Path -and $_.Path.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase) })
    if ($found.Count) {
        Step "Closing the running app..."
        $found | Stop-Process -Force -ErrorAction SilentlyContinue
        Start-Sleep -Seconds 2
    }
}

# Three tries. From the second one uv trusts the Windows certificate store:
# antivirus and office proxies often replace certificates with their own.
function Invoke-Retry([string]$What, [scriptblock]$Action) {
    for ($n = 1; ; $n++) {
        try { & $Action; return }
        catch {
            if ($n -ge 3) { throw "$What failed: $($_.Exception.Message)" }
            Step "$What failed, trying again: $($_.Exception.Message)"
            $env:UV_NATIVE_TLS = "true"
            Start-Sleep -Seconds (3 * $n)
        }
    }
}

# Downloads a file from the first address that works. A stalled connection is
# dropped after 20 seconds: some providers let a connection open and then
# deliver nothing, and Invoke-WebRequest would wait for minutes.
function Get-File([string[]]$Urls, [string]$Out) {
    $curl = Join-Path $env:SystemRoot "System32\curl.exe"
    if (Test-Path $curl) {
        foreach ($u in $Urls) {
            & $curl -fsSL --connect-timeout 15 --speed-limit 1024 --speed-time 20 -o $Out $u
            if ($LASTEXITCODE -eq 0) { return }
        }
    }
    # No curl (old Windows 10), or a proxy that only Windows itself knows about
    $last = $null
    foreach ($u in $Urls) {
        try { Invoke-WebRequest -UseBasicParsing -Uri $u -OutFile $Out -TimeoutSec 20; return } catch { $last = $_ }
    }
    throw $last
}

function Invoke-Uv {
    & $UvExe @args
    if ($LASTEXITCODE -ne 0) { throw "uv $($args[0]) $($args[1]): exit code $LASTEXITCODE" }
}

if ($Uninstall) {
    Stop-App
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Remove-Item $StartLnk, $DeskLnk -Force -ErrorAction SilentlyContinue
    Remove-Item $Base -Recurse -Force -ErrorAction SilentlyContinue
    Step "Removed. Backups and %USERPROFILE%\.claude-data-backup settings were kept."
    return
}

New-Item -ItemType Directory -Force -Path $Base | Out-Null

if (-not $Bundle) {
# 1. uv - our own copy, so nothing on this PC can break it (and PATH is not touched).
# GitHub first: astral.sh servers do not answer in some networks.
$UvExe = Join-Path $UvDir "uv.exe"
if (-not (Test-Path $UvExe)) {
    Step "Installing uv..."
    $uvZip = "uv-x86_64-pc-windows-msvc.zip"
    try {
        Invoke-Retry "uv download" {
            New-Item -ItemType Directory -Force -Path $UvDir | Out-Null
            Get-File "https://github.com/astral-sh/uv/releases/latest/download/$uvZip" (Join-Path $UvDir $uvZip)
            Expand-Archive -Path (Join-Path $UvDir $uvZip) -DestinationPath $UvDir -Force
            Remove-Item (Join-Path $UvDir $uvZip) -Force
            if (-not (Test-Path $UvExe)) { throw "uv.exe was not installed" }
        }
    } catch {
        # Last resort: uv that is already on this PC
        $sys = @((Get-Command uv -ErrorAction SilentlyContinue).Source, (Join-Path $env:USERPROFILE ".local\bin\uv.exe")) |
            Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
        if (-not $sys) { throw }
        $UvExe = $sys
    }
}

# 2. Source: GitHub archive (default) or a local checkout (-SourceDir, for testing)
if ($SourceDir) {
    Step "Copying source from $SourceDir..."
    if (Test-Path $AppDir) { Remove-Item $AppDir -Recurse -Force }
    New-Item -ItemType Directory -Path $AppDir | Out-Null
    foreach ($item in @("pyproject.toml", "README.md", "src")) {
        Copy-Item (Join-Path $SourceDir $item) $AppDir -Recurse
    }
} else {
    Step "Downloading $Repo ($Ref)..."
    $tmp = Join-Path ([IO.Path]::GetTempPath()) ("cdb-" + [guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $tmp | Out-Null
    try {
        $zip = Join-Path $tmp "src.zip"
        Invoke-Retry "App download" {
            Get-File "https://codeload.github.com/$Repo/zip/refs/heads/$Ref" $zip
        }
        Expand-Archive -Path $zip -DestinationPath $tmp -Force
        $src = Get-ChildItem $tmp -Directory | Select-Object -First 1
        if (-not $src) { throw "Archive is empty" }
        if (Test-Path $AppDir) { Remove-Item $AppDir -Recurse -Force }
        Move-Item $src.FullName $AppDir
    } finally {
        Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
    }
}

}   # -not $Bundle

# 3. Python - our own copy too.
# The real folder is used, not the "cpython-3.12-..." junction made by uv:
# Windows may refuse to follow junctions created without admin rights.
function Find-BasePython {
    Get-ChildItem $PyHome -Directory -Filter "cpython-3.12.*" -ErrorAction SilentlyContinue |
        Where-Object { -not ($_.Attributes -band [IO.FileAttributes]::ReparsePoint) } |
        ForEach-Object { Join-Path $_.FullName "python.exe" } | Where-Object { Test-Path $_ } | Select-Object -Last 1
}
function Test-BasePython($exe) {
    if (-not $exe -or -not (Test-Path $exe)) { return $false }
    & $exe -c "import venv, ssl, pip" | Out-Null
    return ($LASTEXITCODE -eq 0)
}
if ($Bundle) {
    Step "Unpacking..."
    $unpacked = Join-Path $Base "bundle.tmp"
    if (Test-Path $unpacked) { Remove-Item $unpacked -Recurse -Force }
    Add-Type -AssemblyName System.IO.Compression.FileSystem   # Expand-Archive takes minutes here
    [IO.Compression.ZipFile]::ExtractToDirectory($Bundle, $unpacked)
    $new = Get-ChildItem (Join-Path $unpacked "python") -Directory | Select-Object -First 1
    $target = Join-Path $PyHome $new.Name
    $BasePy = Join-Path $target "python.exe"
    if (-not (Test-BasePython $BasePy)) {
        Stop-App
        New-Item -ItemType Directory -Force -Path $PyHome | Out-Null
        if (Test-Path $target) { Remove-Item $target -Recurse -Force }
        Move-Item $new.FullName $target
    }
} else {
    $BasePy = Find-BasePython
    if (-not (Test-BasePython $BasePy)) {
        Step "Getting Python 3.12..."
        $env:UV_PYTHON_INSTALL_MIRROR = "https://github.com/astral-sh/python-build-standalone/releases/download"
        try { Invoke-Retry "Python download" { Invoke-Uv python install 3.12 --install-dir $PyHome --reinstall --no-bin --no-registry } }
        finally { Remove-Item Env:UV_PYTHON_INSTALL_MIRROR -ErrorAction SilentlyContinue }
        $BasePy = Find-BasePython
    }
}
if (-not (Test-BasePython $BasePy)) { throw "Python 3.12 does not start" }

# 4. Environment: always built from scratch, so any broken state heals itself.
# The previous one is kept until the new one is proven to work.
# "python -m venv" and not "uv venv": the latter has a console pythonw.exe,
# which opens a black window behind the app.
Stop-App
if (Test-Path $OldVenv) {   # an earlier install was interrupted
    if (Test-Path $VenvDir) { Remove-Item $VenvDir -Recurse -Force }
    Rename-Item $OldVenv (Split-Path $VenvDir -Leaf)
}
if (Test-Path $VenvDir) { Invoke-Retry "Closing the app" { Rename-Item $VenvDir (Split-Path $OldVenv -Leaf) } }
try {
    Step "Installing the app and everything it needs..."
    & $BasePy -m venv --without-pip $VenvDir
    if ($LASTEXITCODE -ne 0) { throw "python -m venv failed ($LASTEXITCODE)" }
    if ($Bundle) {
        & $BasePy -m pip --python $Py --disable-pip-version-check install --quiet --no-index --find-links (Join-Path $unpacked "wheels") claude-data-backup
        if ($LASTEXITCODE -ne 0) { throw "Package install failed ($LASTEXITCODE)" }
    } else {
        Invoke-Retry "Package install" {
            Invoke-Uv pip install --python $Py --refresh-package claude-data-backup --reinstall-package claude-data-backup $AppDir
        }
    }
    Step "Checking that the app starts..."
    & $Py -c "import webview, win32crypt, claude_data_backup.app_web, claude_data_backup.cloud, claude_data_backup.scheduled_run"
    if ($LASTEXITCODE -ne 0) { throw "The installed app does not start ($LASTEXITCODE)" }
} catch {
    $problem = $_
    Stop-App
    Remove-Item $VenvDir -Recurse -Force -ErrorAction SilentlyContinue
    if (Test-Path $OldVenv) {
        Rename-Item $OldVenv (Split-Path $VenvDir -Leaf)
        Step "The previous version was put back."
    }
    throw $problem
}
Remove-Item $OldVenv -Recurse -Force -ErrorAction SilentlyContinue
if ($Bundle) { Remove-Item $unpacked, $AppDir -Recurse -Force -ErrorAction SilentlyContinue }
Remove-Item Env:UV_NATIVE_TLS -ErrorAction SilentlyContinue

# 5. WebView2 draws the app window. Windows 11 has it, some Windows 10 PCs do not.
function Test-WebView2 {
    $id = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
    foreach ($k in "HKLM:\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\$id", "HKLM:\SOFTWARE\Microsoft\EdgeUpdate\Clients\$id", "HKCU:\Software\Microsoft\EdgeUpdate\Clients\$id") {
        $v = (Get-ItemProperty $k -ErrorAction SilentlyContinue).pv
        if ($v -and $v -ne "0.0.0.0") { return $true }
    }
    return $false
}
if (Test-WebView2) { Step "WebView2 is present." }
else {
    Step "Installing WebView2 (from Microsoft)..."
    $wv = Join-Path ([IO.Path]::GetTempPath()) ("webview2-" + [guid]::NewGuid().ToString("N") + ".exe")
    try {
        Invoke-Retry "WebView2 download" {
            Get-File "https://go.microsoft.com/fwlink/p/?LinkId=2124703" $wv
        }
        $sig = Get-AuthenticodeSignature $wv
        if ($sig.Status -ne "Valid" -or $sig.SignerCertificate.Subject -notmatch "O=Microsoft Corporation") { throw "WebView2 file is not signed by Microsoft" }
        Start-Process $wv -ArgumentList "/silent", "/install" -Wait
        if (-not (Test-WebView2)) { throw "WebView2 was not installed" }
    } finally { Remove-Item $wv -Force -ErrorAction SilentlyContinue }
}

# 6. Shortcuts
$icon = & $Py -c "import claude_data_backup, pathlib; print(pathlib.Path(claude_data_backup.__file__).with_name('app-icon.ico'))"
$shell = New-Object -ComObject WScript.Shell
foreach ($lnk in @($StartLnk, $DeskLnk)) {
    $s = $shell.CreateShortcut($lnk)
    $s.TargetPath = $AppExe
    $s.Arguments = ""
    $s.WorkingDirectory = $env:USERPROFILE
    if ($icon -and (Test-Path $icon)) { $s.IconLocation = $icon }
    $s.Description = "Claude Backup"
    $s.Save()
}

# If a daily task exists (older install), point it at this install.
if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    $a = New-ScheduledTaskAction -Execute $RunExe -WorkingDirectory $env:USERPROFILE
    Set-ScheduledTask -TaskName $TaskName -Action $a | Out-Null
    Step "Daily task updated to use this install."
}

Step "Done. Shortcut 'Claude Backup' is in the Start menu and on the Desktop."
if (-not $NoLaunch) { Start-Process -FilePath $AppExe -WorkingDirectory $env:USERPROFILE }
