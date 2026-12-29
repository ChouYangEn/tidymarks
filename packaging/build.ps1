<#
.SYNOPSIS
  Builds the Bookmark Tagger Windows installer (BookmarkTagger-Setup-<version>.exe) with Inno Setup.

.DESCRIPTION
  Same approach as the owner's KaraStrum project (a relocatable CPython + the program files + an Inno Setup
  per-user installer; no PyInstaller, no compiled exe of our own):
  1. Downloads the relocatable CPython 3.11 (python-build-standalone, install_only) and checks its SHA-256.
     Stages it without *.pdb, include\, libs\ and CPython's own tests; checks tkinter / ssl / sqlite3 import.
  2. Installs the app's dependencies (requirements.txt minus pytest, pinned by packaging\constraints.txt,
     wheels only) straight into the staged Python - unlike KaraStrum nothing is downloaded on first start,
     the installer works offline. Writes app\packaging\installed-packages.txt (pip freeze).
  3. Copies the program: app\, run.py, starter.pyw, VERSION, data\schema.example.json (seeds the user's
     tag definitions), data\sample_bookmarks.html, the icon, README.md, LICENSE (when present).
     Syntax-checks everything and runs a smoke test: the staged launcher in console mode with a throw-away
     BOOKMARK_TAGGER_HOME must answer on /__starter__/ping and serve / with HTTP 200, then stop.
  4. Compiles packaging\bookmark-tagger.iss with ISCC.exe. Without -Iscc it looks in PATH and the usual
     install folders, else downloads Inno Setup 6.7.4 (SHA-256 + Authenticode checked) and unpacks it in
     portable mode into -WorkDir (no registry entries, no Start menu).
  5. Writes <installer>.sha256 and fails when the installer is bigger than -MaxMB.
  Every download is pinned (URL + SHA-256) except the PyPI wheels (pinned by version in constraints.txt).
  Nothing is installed on this computer.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File packaging\build.ps1
  powershell -ExecutionPolicy Bypass -File packaging\build.ps1 -StageOnly
#>
param(
  [string]$Version = "",
  [string]$WorkDir = "",
  [string]$OutDir = "",
  [string]$Iscc = "",
  [int]$MaxMB = 150,
  [switch]$StageOnly,
  [switch]$SkipSmokeTest
)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

# ---- pinned downloads (same pins as KaraStrum's packaging\build.ps1)
$PyBuild  = "cpython-3.11.18+20261110"
$PyUrl    = "https://github.com/astral-sh/python-build-standalone/releases/download/20261110/cpython-3.11.18%2B20261110-x86_64-pc-windows-msvc-install_only.tar.gz"
$PySha    = "5ca7e23bbcc8933a75f4ae9c3a5e5d1ffae5fd143aec9a9d77cf5124cc6e0eef"
$InnoVer  = "6.7.4"
$InnoUrl  = "https://github.com/jrsoftware/issrc/releases/download/is-6_7_4/innosetup-6.7.4.exe"
$InnoSha  = "a549929319f9120716677c685535ca4671e4b937b5fdc87e2585f32d8eb30e8c"
$IslUrl   = "https://raw.githubusercontent.com/jrsoftware/issrc/is-6_7_4/Files/Languages/Unofficial/ChineseTraditional.isl"
$IslSha   = "ab22b0ebf82969d1c9a7208e0e9f60e5119c0c95b9dacc00eb8e5582c7d3c604"

$Pack = $PSScriptRoot
$Root = Split-Path -Parent $Pack
if (-not $WorkDir) { $WorkDir = Join-Path $Pack "_build" }
if (-not $OutDir) { $OutDir = Join-Path $Pack "dist" }
$WorkDir = [IO.Path]::GetFullPath($WorkDir)
$OutDir = [IO.Path]::GetFullPath($OutDir)
$Dl = Join-Path $WorkDir "downloads"
$Stage = Join-Path $WorkDir "stage"
New-Item -ItemType Directory -Force $Dl, $OutDir | Out-Null

function Step($msg) { Write-Host "==> $msg" -ForegroundColor Cyan }

if (-not $Version) {
  $Version = ([IO.File]::ReadAllText((Join-Path $Root "VERSION"))).Trim()
}
if ($Version -notmatch '^\d+\.\d+\.\d+$') { throw "version '$Version' is not X.Y.Z (Inno Setup's VersionInfoVersion needs numbers)" }
Write-Host "Bookmark Tagger $Version"

function Get-Verified([string]$Url, [string]$Sha, [string]$Dest) {
  if ((Test-Path $Dest) -and ((Get-FileHash $Dest -Algorithm SHA256).Hash -eq $Sha.ToUpper())) { return }
  $part = "$Dest.part"
  Write-Host "    download $Url"
  $curl = Join-Path $env:SystemRoot "System32\curl.exe"
  if (Test-Path $curl) {
    & $curl -fL --retry 5 --retry-delay 3 -sS -o $part $Url
    if ($LASTEXITCODE -ne 0) { throw "download failed: $Url" }
  } else {
    Invoke-WebRequest -UseBasicParsing -Uri $Url -OutFile $part
  }
  $got = (Get-FileHash $part -Algorithm SHA256).Hash
  if ($got -ne $Sha.ToUpper()) { Remove-Item $part -Force; throw "SHA-256 mismatch for $Url`n  expected $Sha`n  got      $got" }
  Move-Item -Force $part $Dest
}

# ---- 1. CPython
Step "CPython $PyBuild"
$pyTar = Join-Path $Dl "$PyBuild-install_only.tar.gz"
Get-Verified $PyUrl $PySha $pyTar
if (Test-Path $Stage) { Remove-Item -Recurse -Force $Stage }
New-Item -ItemType Directory -Force $Stage | Out-Null
$tar = Join-Path $env:SystemRoot "System32\tar.exe"
& $tar -xzf $pyTar -C $Stage
if ($LASTEXITCODE -ne 0) { throw "tar failed" }
$Py = Join-Path $Stage "python"
Get-ChildItem $Py -Recurse -Filter *.pdb | Remove-Item -Force
foreach ($d in "include", "libs", "Lib\test", "Lib\idlelib\idle_test", "Lib\tkinter\test", "Lib\lib2to3\tests") {
  $p = Join-Path $Py $d
  if (Test-Path $p) { Remove-Item -Recurse -Force $p }
}
Get-ChildItem (Join-Path $Py "DLLs") -Filter "_test*.pyd" | Remove-Item -Force
$PyExe = Join-Path $Py "python.exe"
& $PyExe -I -c "import sys, tkinter, ssl, sqlite3; assert sys.version_info[:2] == (3, 11), sys.version"
if ($LASTEXITCODE -ne 0) { throw "the staged Python does not work" }

# ---- 2. dependencies into the staged Python
Step "dependencies (requirements.txt without pytest, constraints.txt)"
$req = Join-Path $WorkDir "requirements-installer.txt"
$lines = Get-Content (Join-Path $Root "requirements.txt") -Encoding UTF8 | ForEach-Object { ($_ -split '#')[0].Trim() } |
  Where-Object { $_ -and ($_ -notmatch '^(pytest)\b') }
[IO.File]::WriteAllLines($req, [string[]]$lines)
& $PyExe -I -m pip --version | Out-Null
if ($LASTEXITCODE -ne 0) { & $PyExe -I -m ensurepip --default-pip; if ($LASTEXITCODE -ne 0) { throw "ensurepip failed" } }
& $PyExe -I -m pip install --disable-pip-version-check --no-warn-script-location --only-binary=:all: `
  -r $req -c (Join-Path $Pack "constraints.txt")
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }

# ---- 3. program files
Step "program files"
$App = Join-Path $Stage "app"
New-Item -ItemType Directory -Force $App, (Join-Path $App "packaging"), (Join-Path $App "data") | Out-Null
foreach ($f in "run.py", "starter.pyw", "VERSION", "requirements.txt", "README.md") {
  Copy-Item (Join-Path $Root $f) (Join-Path $App $f)
}
foreach ($f in "schema.example.json", "sample_bookmarks.html") {
  $src = Join-Path $Root "data\$f"
  if (-not (Test-Path $src)) { throw "data\$f is missing" }
  Copy-Item $src (Join-Path $App "data\$f")
}
Copy-Item -Recurse (Join-Path $Root "app") (Join-Path $App "app")
Copy-Item (Join-Path $Pack "bookmark-tagger.ico") (Join-Path $App "packaging\bookmark-tagger.ico")
$License = Get-ChildItem $Root -File | Where-Object { $_.Name -match '^LICENSE(\.md|\.txt)?$' } | Select-Object -First 1
if ($License) { Copy-Item $License.FullName (Join-Path $Stage "LICENSE.txt") }
else { Write-Host "    note: no LICENSE file in the repo; the installer shows no license page" -ForegroundColor Yellow }
& $PyExe -I -m pip freeze --disable-pip-version-check | Set-Content -Encoding UTF8 (Join-Path $App "packaging\installed-packages.txt")
$dirty = $null
try { $dirty = (& git -C $Root status --porcelain 2>$null) } catch { }
if ($dirty) { Write-Host "    note: the working tree has uncommitted changes; they are included" -ForegroundColor Yellow }
& $PyExe -I -m compileall -q $App | Out-Null
if ($LASTEXITCODE -ne 0) { throw "a program file does not compile" }

if (-not $SkipSmokeTest) {
  Step "smoke test (staged launcher, throw-away data folder)"
  $SmokeHome = Join-Path $WorkDir "smoke-home"
  if (Test-Path $SmokeHome) { Remove-Item -Recurse -Force $SmokeHome }
  $env:BOOKMARK_TAGGER_HOME = $SmokeHome
  $Launcher = Join-Path $App "starter.pyw"
  $proc = Start-Process -FilePath $PyExe -ArgumentList @("-I", "`"$Launcher`"", "--console", "--no-browser", "--port", "5899") `
    -PassThru -WindowStyle Hidden -RedirectStandardOutput (Join-Path $WorkDir "smoke.out.log") -RedirectStandardError (Join-Path $WorkDir "smoke.err.log")
  $ok = $false
  for ($i = 0; $i -lt 60 -and -not $ok; $i++) {
    Start-Sleep -Milliseconds 500
    try {
      $ping = Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 "http://127.0.0.1:5899/__starter__/ping"
      $page = Invoke-WebRequest -UseBasicParsing -TimeoutSec 20 "http://127.0.0.1:5899/"
      $ok = ($ping.Content -match "bookmark-tagger") -and ($page.StatusCode -eq 200)
    } catch { }
  }
  & $PyExe -I $Launcher --stop | Out-Null
  Start-Sleep -Seconds 1
  if (-not $proc.HasExited) { Stop-Process -Id $proc.Id -Force }
  Remove-Item Env:\BOOKMARK_TAGGER_HOME
  $seeded = Test-Path (Join-Path $SmokeHome "data\schema.json")
  if (-not $ok -or -not $seeded) {
    Get-Content (Join-Path $WorkDir "smoke.err.log") -ErrorAction SilentlyContinue | Select-Object -Last 30
    throw "smoke test failed (server answered: $ok, schema.json seeded from the example: $seeded)"
  }
  Remove-Item -Recurse -Force $SmokeHome
  Write-Host "    ok: ping + / answered, schema.json seeded from schema.example.json"
}
# running the staged Python wrote __pycache__ folders: ship a clean tree
Get-ChildItem $App, $Py -Recurse -Directory -Filter __pycache__ | Remove-Item -Recurse -Force
if ($StageOnly) { Write-Host "staged: $Stage"; exit 0 }

# ---- 4. Inno Setup
Step "Inno Setup"
function Find-Iscc {
  if ($Iscc) { return $Iscc }
  $c = Get-Command ISCC.exe -ErrorAction SilentlyContinue
  if ($c) { return $c.Source }
  foreach ($k in "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Inno Setup 6_is1",
                 "HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Inno Setup 6_is1",
                 "HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\Inno Setup 6_is1") {
    $loc = (Get-ItemProperty $k -ErrorAction SilentlyContinue).InstallLocation
    if ($loc -and (Test-Path (Join-Path $loc "ISCC.exe"))) { return (Join-Path $loc "ISCC.exe") }
  }
  $portable = Join-Path $WorkDir "tools\innosetup-$InnoVer\ISCC.exe"
  if (Test-Path $portable) { return $portable }
  $exe = Join-Path $Dl "innosetup-$InnoVer.exe"
  Get-Verified $InnoUrl $InnoSha $exe
  $sig = Get-AuthenticodeSignature $exe
  if ($sig.Status -ne "Valid") { throw "Inno Setup installer signature: $($sig.Status)" }
  $dir = Split-Path $portable
  # portable mode: no uninstaller, no registry entries, no Start menu / desktop icons
  $p = Start-Process -FilePath $exe -Wait -PassThru -ArgumentList @("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART",
        "/CURRENTUSER", "/PORTABLE=1", "/NOICONS", "/DIR=`"$dir`"")
  if ($p.ExitCode -ne 0 -or -not (Test-Path $portable)) { throw "unpacking Inno Setup failed ($($p.ExitCode))" }
  return $portable
}
$IsccExe = Find-Iscc
Write-Host "    $IsccExe"
$IslDir = Join-Path $WorkDir "isl"
New-Item -ItemType Directory -Force $IslDir | Out-Null
Get-Verified $IslUrl $IslSha (Join-Path $IslDir "ChineseTraditional.isl")
# ISCC reads scripts without a BOM in the ANSI code page: compile a UTF-8-with-BOM, CRLF copy
$iss = Join-Path $WorkDir "bookmark-tagger.iss"
$text = [IO.File]::ReadAllText((Join-Path $Pack "bookmark-tagger.iss"), [Text.Encoding]::UTF8) -replace "`r?`n", "`r`n"
[IO.File]::WriteAllText($iss, $text, (New-Object Text.UTF8Encoding $true))
$isccArgs = @("/Qp", "/DAppVersion=$Version", "/DStageDir=$Stage", "/DOutDir=$OutDir", "/DIslDir=$IslDir",
              "/DIconFile=$(Join-Path $Pack 'bookmark-tagger.ico')")
if ($License) { $isccArgs += "/DLicenseFile=$(Join-Path $Stage 'LICENSE.txt')" }
& $IsccExe @isccArgs $iss
if ($LASTEXITCODE -ne 0) { throw "ISCC failed ($LASTEXITCODE)" }

# ---- 5. result
$setup = Join-Path $OutDir "BookmarkTagger-Setup-$Version.exe"
$sha = (Get-FileHash $setup -Algorithm SHA256).Hash.ToLower()
[IO.File]::WriteAllText("$setup.sha256", "$sha *BookmarkTagger-Setup-$Version.exe`n", (New-Object Text.UTF8Encoding $false))
$mb = (Get-Item $setup).Length / 1MB
Write-Host ("installer: {0}  ({1:N1} MB)" -f $setup, $mb) -ForegroundColor Green
Write-Host "SHA-256:   $sha"
if ($mb -gt $MaxMB) { throw ("the installer is {0:N1} MB, more than {1} MB" -f $mb, $MaxMB) }
