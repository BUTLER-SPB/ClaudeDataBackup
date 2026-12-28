# CI: drives dist\ClaudeBackup-Setup.exe on a clean Windows. ASCII-only.
# Do not run on your own PC: it installs and then removes the app.
$ErrorActionPreference = "Stop"
if (-not $env:GITHUB_ACTIONS) { throw "CI only" }
# Install the code under test, not main
if ($env:IS_TAG -ne "true") { $env:CDB_REF = $env:REF_NAME }

$setup = Resolve-Path dist\ClaudeBackup-Setup.exe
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

# 1. The wizard as a person sees it: click through with the keyboard
$p = Start-Process $setup -ArgumentList "/LOG=$PWD\shots\wizard.log" -PassThru
Start-Sleep 6; Shot "1-welcome"
$sh = New-Object -ComObject WScript.Shell
$title = (Get-Process | Where-Object { $_.ProcessName -like "ClaudeBackup-Setup*" -and $_.MainWindowTitle } | Select-Object -First 1)
Check $title "wizard window is visible"
$null = $sh.AppActivate($title.Id); Start-Sleep 1; $sh.SendKeys("{ENTER}")
for ($i = 0; $i -lt 150 -and -not (Test-Path $unkey); $i++) { Start-Sleep 2; if ($i -in 1, 5, 12) { Shot "2-progress-$i" }
    if (Select-String -Path shots\wizard.log -Pattern "PrepareToInstall failed" -Quiet) { Shot "failed"; Get-Content shots\wizard.log -Tail 40; throw "FAIL  wizard could not install" } }
Start-Sleep 3; Shot "3-finish"
Check (Test-Path $unkey) "listed in Windows Apps"
Check (Test-Path $app) "app installed"
foreach ($l in $links) { Check (Test-Path $l) "shortcut $l" }
# Finish with the "open the app" box ticked
$null = $sh.AppActivate($title.Id); Start-Sleep 1; $sh.SendKeys("{ENTER}")
for ($i = 0; $i -lt 30 -and -not (App-Processes).Count; $i++) { Start-Sleep 1 }
Start-Sleep 8; Shot "4-app"
$run = App-Processes
Check ($run.Count -gt 0) "app is running after the wizard: $($run.ProcessName -join ', ')"
Check $p.HasExited "wizard closed"

# 2. Update while the app is open
Run-Setup "update.log"
Check ((App-Processes).Count -eq 0) "open app was closed for the update"
& "$venv\Scripts\python.exe" -c "import claude_data_backup as c; print('version', c.__version__)"
Check ($LASTEXITCODE -eq 0) "package imports after the update"

# 3. No internet source: a clear failure, exit code not 0, the old app still there
$ref = $env:CDB_REF; $env:CDB_REF = "no-such-branch"
$p = Start-Process $setup -ArgumentList "/VERYSILENT", "/SUPPRESSMSGBOXES", "/LOG=$PWD\shots\fail.log" -PassThru -Wait
Check ($p.ExitCode -ne 0) "download failure is reported (exit $($p.ExitCode))"
Check (Test-Path $app) "failed update keeps the installed app"
$env:CDB_REF = $ref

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
