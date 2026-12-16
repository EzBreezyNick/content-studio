# Pull the latest Content Studio and reinstall. Your library data is stored separately and is not touched.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
git pull --ff-only
powershell -ExecutionPolicy Bypass -File setup.ps1
& .venv\Scripts\python.exe -m pytest -q
