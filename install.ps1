# One-shot installer for the manhwa render pipeline (Windows / PowerShell).
#
# Usage (in PowerShell, from the repo root):
#   .\install.ps1
#
# What it does:
#   1) Checks for ffmpeg/ffprobe, installs via winget if missing.
#   2) Checks for python (>= 3.9), installs via winget if missing.
#   3) Creates .\.venv and installs requirements.
#   4) Detects the fastest available encoder and caches the result.
#
# Idempotent: safe to re-run.

$ErrorActionPreference = "Stop"

function Log    { param($msg) Write-Host "[install] $msg" -ForegroundColor Green }
function Warn   { param($msg) Write-Host "[install] $msg" -ForegroundColor Yellow }
function Fail   { param($msg) Write-Host "[install] $msg" -ForegroundColor Red; exit 1 }

$repoDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $repoDir

# ---------------------------------------------------------------------------
# Allow this script to run if ExecutionPolicy is Restricted
# ---------------------------------------------------------------------------
$policy = Get-ExecutionPolicy -Scope CurrentUser
if ($policy -eq "Restricted" -or $policy -eq "Undefined") {
    Warn "PowerShell ExecutionPolicy is '$policy'. Setting RemoteSigned for CurrentUser..."
    Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned -Force
}

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
function Test-Cmd { param($name) [bool](Get-Command $name -ErrorAction SilentlyContinue) }

function Refresh-Path {
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" +
                [Environment]::GetEnvironmentVariable("Path", "User")
}

if (-not (Test-Cmd winget)) {
    Fail "winget not found. Install 'App Installer' from the Microsoft Store, then re-run."
}

# ---------------------------------------------------------------------------
# ffmpeg
# ---------------------------------------------------------------------------
if (-not (Test-Cmd ffmpeg) -or -not (Test-Cmd ffprobe)) {
    Log "Installing FFmpeg via winget..."
    winget install --silent --accept-source-agreements --accept-package-agreements `
        --id Gyan.FFmpeg
    Refresh-Path
    if (-not (Test-Cmd ffmpeg)) {
        Fail "FFmpeg installed but not on PATH. Restart the terminal and re-run, or add C:\ffmpeg\bin to PATH."
    }
} else {
    Log ("ffmpeg present: " + (ffmpeg -version 2>$null | Select-Object -First 1))
}

# ---------------------------------------------------------------------------
# python
# ---------------------------------------------------------------------------
$pyOk = $false
if (Test-Cmd python) {
    $ver = (python -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')").Trim()
    $major,$minor = $ver.Split('.') | ForEach-Object { [int]$_ }
    if ($major -gt 3 -or ($major -eq 3 -and $minor -ge 9)) { $pyOk = $true }
}
if (-not $pyOk) {
    Log "Installing Python 3.12 via winget..."
    winget install --silent --accept-source-agreements --accept-package-agreements `
        --id Python.Python.3.12
    Refresh-Path
    if (-not (Test-Cmd python)) {
        Fail "Python installed but not on PATH. Restart the terminal and re-run."
    }
}
$pyVer = (python -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')").Trim()
Log "python $pyVer OK"

# ---------------------------------------------------------------------------
# venv + requirements
# ---------------------------------------------------------------------------
if (-not (Test-Path ".venv")) {
    Log "Creating virtualenv at .venv"
    python -m venv .venv
}

$venvPython = Join-Path $repoDir ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPython)) {
    Fail "venv creation failed: $venvPython missing."
}

Log "Installing Python dependencies"
& $venvPython -m pip install --quiet --upgrade pip
& $venvPython -m pip install --quiet -r requirements.txt

# ---------------------------------------------------------------------------
# Encoder detection
# ---------------------------------------------------------------------------
Log "Auto-detecting fastest available encoder (one-time)"
try {
    & $venvPython pipeline.py --detect-encoder
} catch {
    Warn "Encoder detection had issues; libx264 will be used as fallback."
}

# ---------------------------------------------------------------------------
# Done
# ---------------------------------------------------------------------------
Write-Host ""
Write-Host "[install] Setup complete." -ForegroundColor Green
Write-Host @"

Next steps:
  1) Put your data into a project folder, e.g. .\my_project:
       my_project\images\0001.png, 0002.png, ...
       my_project\voices\0001.mp3, 0002.mp3, ...
  2) Run the pipeline:
       .\run.bat .\my_project
     or:
       .\.venv\Scripts\Activate.ps1
       python pipeline.py .\my_project

"@
