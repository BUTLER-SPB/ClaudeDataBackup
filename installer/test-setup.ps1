# CI: drives dist\ClaudeBackup-Setup.exe on a clean Windows. ASCII-only.
# Do not run on your own PC: it installs and then removes the app.
param([switch]$Upgrade)   # start from version 0.9.0 instead of a clean PC

$ErrorActionPreference = "Stop"
if (-not $env:GITHUB_ACTIONS) { throw "CI only" }
# Networks where servers do not answer: the connection hangs, as at some providers.
$hosts = "$env:SystemRoot\System32\drivers\etc\hosts"; $hostsWas = Get-Content $hosts -Raw
$astral = "astral.sh", "releases.astral.sh"
$all = $astral + "github.com", "codeload.github.com", "raw.githubusercontent.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com", "pypi.org", "files.pythonhosted.org"
function Set-Blocked([string[]]$names) {
    Set-Content $hosts ($hostsWas + "`r`n" + (($names | ForEach-Object { "10.255.255.1 $_" }) -join "`r`n")) -Encoding ascii
    ipconfig /flushdns | Out-Null
}
# People run setup without admin rights, but the CI user is an admin, and Windows treats
# the two differently (folder junctions). This starts a program with plain user rights.
$plain = "$env:LOCALAPPDATA\Temp\cdb-ci"; New-Item -ItemType Directory -Force $plain | Out-Null
function Start-Plain([string]$name, [string[]]$lines) {
    # As when started from Explorer: no PowerShell 7 module path, no traces of GitHub Actions
    (@("@echo off", "set PSModulePath=", "set GITHUB_PATH=", "set GITHUB_ENV=", "set GITHUB_ACTIONS=", "set CI=") + $lines) | Set-Content "$plain\$name.cmd" -Encoding ascii
    & runas /trustlevel:0x20000 "cmd /c $plain\$name.cmd"
    # Newer Windows wants the architecture, older does not know the option
    if ($LASTEXITCODE) { & runas /machine:amd64 /trustlevel:0x20000 "cmd /c $plain\$name.cmd" }
    "runas $name exit code $LASTEXITCODE"
}

$setup = "$env:USERPROFILE\Downloads\ClaudeBackup-Setup.exe"
New-Item -ItemType Directory -Force (Split-Path $setup) | Out-Null
Copy-Item dist\ClaudeBackup-Setup.exe $setup -Force
$wlog = "$plain\wizard.log"
$venv  = "$env:LOCALAPPDATA\ClaudeDataBackup\venv"
$app   = "$venv\Scripts\claude-backup.exe"
$links = @("$([Environment]::GetFolderPath('Desktop'))\Claude Backup.lnk", "$([Environment]::GetFolderPath('Programs'))\Claude Backup.lnk")
$unkey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\{6B0E3C1E-6B0B-4B5F-9C55-2C1B8E0B7A41}_is1"
New-Item -ItemType Directory -Force shots | Out-Null

function Check($ok, $what) { if ($ok) { "OK    $what" } else { throw "FAIL  $what" } }
function Shot($name) {
    try {
        Add-Type -AssemblyName System.Windows.Forms, System.Drawing
        $b = [Windows.Forms.Screen]::PrimaryScreen.Bounds
        $bmp = New-Object Drawing.Bitmap $b.Width, $b.Height
        $g = [Drawing.Graphics]::FromImage($bmp)
        $g.CopyFromScreen(0, 0, 0, 0, $bmp.Size)
        $bmp.Save("$PWD\shots\$name.png")
    } catch { "no screenshot ${name}: $_" }
}
function Run-Setup($log) {
    $p = Start-Process $setup -ArgumentList "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/LOG=$PWD\shots\$log" -PassThru -Wait
    if ($p.ExitCode) { Get-Content "shots\$log" -Tail 60 }
    Check ($p.ExitCode -eq 0) "setup exit code 0 ($log)"
}
function App-Processes { @(Get-Process | Where-Object { $_.Path -and $_.Path.StartsWith("$venv\") }) }

# 0. What people have now: the environment made by the 0.9.0 installer, without admin rights
if ($Upgrade) {
    $sha = "12a88d02a9c4bb8f9f660c916ff0d9ae88e7e76f"
    Invoke-WebRequest https://raw.githubusercontent.com/BUTLER-SPB/ClaudeDataBackup/$sha/scripts/install.ps1 -OutFile "$plain\old.ps1"
    Start-Plain "old" "powershell -NoProfile -ExecutionPolicy Bypass -File $plain\old.ps1 -Ref main -NoLaunch > $plain\old.log 2>&1", "echo done > $plain\old.done"
    for ($i = 0; $i -lt 90 -and -not (Test-Path "$plain\old.done"); $i++) { Start-Sleep 2 }
    if (-not (Test-Path $app)) { Get-Content "$plain\old.log" -Tail 30 }
    Check (Test-Path $app) "old installer made its environment"
    $j = Get-Item "$env:APPDATA\uv\python\cpython-3.12-windows-x86_64-none"
    Check ($j.LinkType -eq "Junction") "old environment goes through a junction"
}

# No internet for everything below, up to the online installer
Set-Blocked $all
curl.exe -s -m 5 -o NUL https://pypi.org/
Check ($LASTEXITCODE -ne 0) "package servers are unreachable"

# 1. The wizard as a person sees it: no admin rights, click through with the keyboard
Start-Plain "wizard" "start `"`" `"$setup`" /LOG=$wlog"
for ($i = 0; $i -lt 30 -and -not (Get-Process | Where-Object { $_.ProcessName -like "ClaudeBackup-Setup*" -and $_.MainWindowTitle }); $i++) { Start-Sleep 1 }
Start-Sleep 2; Shot "1-welcome"
if (-not (Test-Path $wlog)) { Get-Process | Where-Object { $_.ProcessName -like "ClaudeBackup*" } | Format-Table; throw "FAIL  setup did not start" }
Check (Select-String -Path $wlog -Pattern "User privileges: None" -Quiet) "setup runs without admin rights"
$sh = New-Object -ComObject WScript.Shell
$title = (Get-Process | Where-Object { $_.ProcessName -like "ClaudeBackup-Setup*" -and $_.MainWindowTitle } | Select-Object -First 1)
Check $title "wizard window is visible"
$null = $sh.AppActivate($title.Id); Start-Sleep 1; $sh.SendKeys("{ENTER}")
$t0 = Get-Date
for ($i = 0; $i -lt 150 -and -not (Test-Path $unkey); $i++) { Start-Sleep 2; if ($i -in 1, 5, 12) { Shot "2-progress-$i" }
    if (Select-String -Path $wlog -Pattern "PrepareToInstall failed" -Quiet) { Shot "failed"; Copy-Item $wlog shots\; Get-Content $wlog -Tail 40; throw "FAIL  wizard could not install" } }
"OK    installed in $([int]((Get-Date) - $t0).TotalSeconds) s"
Start-Sleep 3; Shot "3-finish"
Check (Test-Path $unkey) "listed in Windows Apps"
Check (Test-Path $app) "app installed"
foreach ($l in $links) { Check (Test-Path $l) "shortcut $l" }
$base = "$env:LOCALAPPDATA\ClaudeDataBackup"
$pyhome = (Select-String -Path "$venv\pyvenv.cfg" -Pattern "^home = (.+)$").Matches[0].Groups[1].Value
Check ($pyhome.StartsWith("$base\python\cpython-3.12.")) "own Python, no junction: $pyhome"
# Finish with the "open the app" box ticked
$null = $sh.AppActivate($title.Id); Start-Sleep 1; $sh.SendKeys("{ENTER}")
for ($i = 0; $i -lt 30 -and -not (App-Processes).Count; $i++) { Start-Sleep 1 }
Start-Sleep 8; Shot "4-app"
Copy-Item $wlog shots\
$run = App-Processes
Check ($run.Count -gt 0) "app is running after the wizard: $($run.ProcessName -join ', ')"
Check (-not (Get-Process | Where-Object { $_.ProcessName -like "ClaudeBackup-Setup*" })) "wizard closed"

# 2. Update while the app is open
Run-Setup "update.log"
Check ((App-Processes).Count -eq 0) "open app was closed for the update"
& "$venv\Scripts\python.exe" -c "import claude_data_backup as c; print('version', c.__version__)"
Check ($LASTEXITCODE -eq 0) "package imports after the update"

# 3. The old version cannot be replaced (a file is held by another program): said so, and it still works
$h = [IO.File]::Open("$venv\pyvenv.cfg", "Open", "Read", "Read")
$p = Start-Process $setup -ArgumentList "/VERYSILENT", "/SUPPRESSMSGBOXES", "/LOG=$PWD\shots\fail.log" -PassThru -Wait
$h.Close()
Check ($p.ExitCode -ne 0) "failure is reported (exit $($p.ExitCode))"
& "$venv\Scripts\python.exe" -c "import claude_data_backup.app_web"
Check ($LASTEXITCODE -eq 0) "failed update keeps the old version working"

# 3a. A broken environment heals
Remove-Item "$venv\Scripts\python.exe", (Get-ChildItem "$base\python" -Recurse -Filter python312.dll | Select-Object -First 1).FullName -Force
Run-Setup "repair.log"
& "$venv\Scripts\python.exe" -c "import claude_data_backup.app_web"
Check ($LASTEXITCODE -eq 0) "broken environment was repaired"

# 3b. The one-line installer from the internet, where astral.sh does not answer
Set-Blocked $astral
$ref = if ($env:IS_TAG -eq "true") { "main" } else { $env:REF_NAME }
$t0 = Get-Date
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install.ps1 -Ref $ref -NoLaunch
Check ($LASTEXITCODE -eq 0) "online installer works without astral.sh, $([int]((Get-Date) - $t0).TotalSeconds) s"
& "$venv\Scripts\python.exe" -c "import claude_data_backup.app_web"
Check ($LASTEXITCODE -eq 0) "app installed online starts"

# 3c. A package that cannot be installed: the previous version comes back and works
$bad = "$env:RUNNER_TEMP\bad"; New-Item -ItemType Directory -Force $bad | Out-Null
Copy-Item pyproject.toml, README.md, src $bad -Recurse -Force
(Get-Content "$bad\pyproject.toml" -Raw).Replace('"requests>=2.31"', '"requests>=999"') | Set-Content "$bad\pyproject.toml"
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install.ps1 -SourceDir $bad -NoLaunch
Check ($LASTEXITCODE -ne 0) "bad package is reported"
& "$venv\Scripts\python.exe" -c "import claude_data_backup.app_web"
Check ($LASTEXITCODE -eq 0) "previous version was put back and works"

Set-Content $hosts $hostsWas -Encoding ascii; ipconfig /flushdns | Out-Null

# 4. Uninstall keeps settings
$cfg = "$env:USERPROFILE\.claude-data-backup"
New-Item -ItemType Directory -Force $cfg | Out-Null; Set-Content "$cfg\keep.txt" "1"
$un = (Get-ItemProperty $unkey).UninstallString.Trim('"')
Start-Process $un -ArgumentList "/VERYSILENT", "/SUPPRESSMSGBOXES" -Wait
for ($i = 0; $i -lt 30 -and (Test-Path $unkey); $i++) { Start-Sleep 1 }
Check (-not (Test-Path $unkey)) "removed from Windows Apps"
Check (-not (Test-Path "$env:LOCALAPPDATA\ClaudeDataBackup")) "app files removed"
foreach ($l in $links) { Check (-not (Test-Path $l)) "shortcut removed" }
Check (Test-Path "$cfg\keep.txt") "settings kept"
