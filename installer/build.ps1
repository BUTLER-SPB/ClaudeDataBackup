# Builds dist\ClaudeBackup-Setup.exe with Python and all packages inside.
# Needs Python 3.12 x64 (with pip) and Inno Setup 6. ASCII-only.
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot)
function Run { & $args[0] @($args | Select-Object -Skip 1); if ($LASTEXITCODE) { throw "$($args[0..2] -join ' '): exit code $LASTEXITCODE" } }

$b = "build\bundle"
Remove-Item $b, dist\bundle.zip -Recurse -Force -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force "$b\python", "$b\wheels", "build\py", dist | Out-Null

# Packages: the app and everything it depends on, as ready wheels
Run python -m pip wheel --quiet . -w "$b\wheels"
# Python itself: the relocatable build that uv uses
Run python -m pip install --quiet uv
Run python -m uv python install 3.12 --install-dir build\py --no-bin --no-registry
$py = Get-ChildItem build\py -Directory -Filter "cpython-3.12.*" | Where-Object { -not $_.LinkType } | Select-Object -Last 1
Copy-Item $py.FullName "$b\python" -Recurse
Get-ChildItem "$b\python" -Recurse -Directory -Include test, __pycache__ | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue

# Stored, not compressed: Inno Setup compresses it better itself
Add-Type -AssemblyName System.IO.Compression.FileSystem
[IO.Compression.ZipFile]::CreateFromDirectory("$PWD\$b", "$PWD\dist\bundle.zip", "NoCompression", $false)

$v = (Select-String -Path pyproject.toml -Pattern '^version = "(.+)"').Matches[0].Groups[1].Value
$iscc = "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe"
if (-not (Test-Path $iscc)) { throw "Inno Setup 6 not found: winget install JRSoftware.InnoSetup" }
Run $iscc /Qp "/DAppVersion=$v" installer\ClaudeBackup.iss
Get-ChildItem dist, "$b\wheels" | Format-Table Name, Length
