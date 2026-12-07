<#
.SYNOPSIS
    Installs SignalWin's Python environment (via uv) and registers the bundled
    SignalVue Virtual Camera driver (BugglesStudio / UnityCapture Modern:
    Windows 11 Media Foundation + DirectShow).
#>
param(
    [switch]$SkipCameraDriver,
    [string]$CameraName = "SignalVue"
)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

Write-Host "[1/2] Syncing SignalWin Python environment with uv..." -ForegroundColor Cyan
uv sync
if ($LASTEXITCODE -ne 0) {
    throw "uv sync failed with exit code $LASTEXITCODE"
}

if (-not $SkipCameraDriver) {
    Write-Host "[2/2] Installing bundled SignalVue Virtual Camera ($CameraName)..." -ForegroundColor Cyan
    uv run signalwin --install-camera
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "Virtual camera driver registration did not complete (exit code $LASTEXITCODE). You can also install it anytime from Settings -> Camera & Microphone."
    }
} else {
    Write-Host "[2/2] Skipping virtual camera driver installation (-SkipCameraDriver)." -ForegroundColor Yellow
}

Write-Host ""
Write-Host "SignalWin is ready. Run: uv run signalwin" -ForegroundColor Green
