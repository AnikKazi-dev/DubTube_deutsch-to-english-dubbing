$ErrorActionPreference = 'Stop'

# Builds a one-folder Windows app at dist\YouTubeDubber\YouTubeDubber.exe

if (!(Test-Path -Path '.venv')) {
  python -m venv .venv
}

.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

pyinstaller --noconfirm --clean `
  YouTubeDubber.spec

Write-Host "Built: dist\\YouTubeDubber\\YouTubeDubber.exe"
