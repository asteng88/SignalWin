<#
.SYNOPSIS
    Builds the standalone SignalWin.exe using PyInstaller (reading the version from VERSION,
    embedding hi-res SignalVue.ico, bundled assets, ModernTtk icon atlas, and excluding unused frameworks).
#>
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$ver = (Get-Content (Join-Path $PSScriptRoot "VERSION") -Raw).Trim()
Write-Host "Building SignalWin v$ver (SignalWin.exe)..." -ForegroundColor Cyan
uv run pyinstaller --clean --noconfirm SignalWin.spec
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller build failed with exit code $LASTEXITCODE"
}

$exe = Join-Path $PSScriptRoot "dist\SignalWin.exe"
$mb = [math]::Round((Get-Item $exe).Length / 1MB, 2)
Write-Host ""
Write-Host "Built: $exe ($mb MB) — v$ver" -ForegroundColor Green
