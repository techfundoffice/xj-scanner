# Build a one-file xj-scan.exe for Windows.
#
# Usage (from the repo root, in PowerShell):
#   pip install pyinstaller
#   .\packaging\build.ps1
#
# Output: dist\xj-scan.exe
#
# Windows note: the binary is built with console=True (see xj-scan.spec).
# This means a console window opens alongside the Tk GUI window.  The
# advantage is that --cli mode and error messages work correctly.  To build
# a purely-windowed variant, change console=True to console=False in the
# .spec file; note that stdout will then be invisible without redirecting it
# inside the application.

$ErrorActionPreference = "Stop"

$repoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $repoRoot

Write-Host "=== xj-scanner build (Windows) ===" -ForegroundColor Cyan
Write-Host "Python: $(python --version)"

# Ensure PyInstaller is installed
python -m pip install --quiet pyinstaller

# Clean previous build artefacts
if (Test-Path build) { Remove-Item -Recurse -Force build }
if (Test-Path dist)  { Remove-Item -Recurse -Force dist  }

# Run PyInstaller
python -m PyInstaller --clean --noconfirm packaging/xj-scan.spec

Write-Host ""
Write-Host "=== Smoke test ===" -ForegroundColor Cyan
.\dist\xj-scan.exe --version
.\dist\xj-scan.exe --cli DEMO --seconds 3
Write-Host ""
Write-Host "--- TRX smoke test ---"
.\dist\xj-scan.exe --vehicle trx --cli DEMO --seconds 3

Write-Host ""
Write-Host "Build complete: dist\xj-scan.exe" -ForegroundColor Green
