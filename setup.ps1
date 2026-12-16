# Content Studio setup for Windows. Safe to run again at any time.
# Installs Python 3.12 and FFmpeg (via winget) if missing, creates a virtual
# environment, installs Content Studio, and adds a desktop shortcut.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

function Have($cmd) { return [bool](Get-Command $cmd -ErrorAction SilentlyContinue) }
function Refresh-Path {
  $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
}

Write-Host "== Content Studio setup ==" -ForegroundColor Cyan

# Python
$py = $null
foreach ($c in @("py -3.12", "py -3.13", "python")) {
  try { $v = & ([scriptblock]::Create("$c --version")) 2>$null; if ($v -match "Python 3\.(1[1-9])") { $py = $c; break } } catch {}
}
if (-not $py) {
  Write-Host "Installing Python 3.12..."
  winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements --silent
  Refresh-Path
  $py = "py -3.12"
}
Write-Host "Python: $py"

# FFmpeg (full build includes h264_nvenc for the RTX GPU and libass/drawtext)
Refresh-Path
if (-not (Have "ffmpeg")) {
  Write-Host "Installing FFmpeg..."
  winget install -e --id Gyan.FFmpeg --accept-package-agreements --accept-source-agreements --silent
  Refresh-Path
}

# Git (for one-command updates: git pull)
Refresh-Path
if (-not (Have "git")) {
  Write-Host "Installing Git..."
  winget install -e --id Git.Git --accept-package-agreements --accept-source-agreements --silent
  Refresh-Path
}

# Virtual environment + package
if (-not (Test-Path ".venv\Scripts\python.exe")) {
  & ([scriptblock]::Create("$py -m venv .venv"))
}
& .venv\Scripts\python.exe -m pip install --upgrade pip --quiet
$extras = "desktop,dev"
if (Have "nvidia-smi") { $extras += ",gpu" }   # CUDA libraries for GPU transcription
& .venv\Scripts\python.exe -m pip install -e ".[$extras]" --quiet
Write-Host "Installed Content Studio into .venv" -ForegroundColor Green

# Desktop shortcut (on the OneDrive Desktop too, if Desktop is synced by OneDrive)
$desktops = @([Environment]::GetFolderPath("Desktop"))
if ($env:OneDrive -and (Test-Path (Join-Path $env:OneDrive "Desktop"))) { $desktops += (Join-Path $env:OneDrive "Desktop") }
$ws = New-Object -ComObject WScript.Shell
foreach ($desktop in ($desktops | Select-Object -Unique)) {
  $lnk = Join-Path $desktop "Content Studio.lnk"
  $s = $ws.CreateShortcut($lnk)
  $s.TargetPath = Join-Path $PSScriptRoot ".venv\Scripts\pythonw.exe"
  $s.Arguments = "-m studio"
  $s.WorkingDirectory = $PSScriptRoot
  $s.Save()
  Write-Host "Desktop shortcut created: $lnk" -ForegroundColor Green
}
Write-Host "Start it from the shortcut, or run:  .venv\Scripts\python -m studio"
