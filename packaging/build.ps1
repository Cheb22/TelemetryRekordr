<#
.SYNOPSIS
    Builds a distributable Windows --onedir bundle of TelemetryStudio using PyInstaller.

.DESCRIPTION
    Prerequisites before building:
      1. Python 3.11+ on PATH.
      2. Download a Windows FFmpeg release build (e.g. Gyan.dev or BtbN essentials/full build)
         and place BOTH executables into the repository's `bin/` folder:
             .\bin\ffmpeg.exe
             .\bin\ffprobe.exe
         (If omitted, TelemetryStudio will fall back to ffmpeg.exe/ffprobe.exe on system PATH.)

    Output:
      dist\TelemetryStudio\TelemetryStudio.exe
#>

[CmdletBinding()]
param(
    [switch]$SkipVenv,
    [switch]$BuildInstaller
)

$ErrorActionPreference = "Stop"
$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..")
Set-Location $RepoRoot

Write-Host "=== TelemetryStudio Windows Build ===" -ForegroundColor Cyan

# Check bundled FFmpeg binaries
$FfmpegExe  = Join-Path $RepoRoot "bin\ffmpeg.exe"
$FfprobeExe = Join-Path $RepoRoot "bin\ffprobe.exe"

if (-not (Test-Path $FfmpegExe) -or -not (Test-Path $FfprobeExe)) {
    Write-Warning "bin\ffmpeg.exe and/or bin\ffprobe.exe were not found."
    Write-Warning "For a fully self-contained .exe distribution, place ffmpeg.exe and ffprobe.exe in:"
    Write-Warning "  $RepoRoot\bin\"
    Write-Warning "Continuing build (runtime will fall back to system PATH if not bundled)..."
} else {
    Write-Host "Found bundled FFmpeg binaries in bin\" -ForegroundColor Green
}

$PythonExe = "python"
if (-not $SkipVenv) {
    $VenvDir = Join-Path $RepoRoot ".venv-build"
    if (-not (Test-Path $VenvDir)) {
        Write-Host "Creating build virtual environment at $VenvDir..."
        python -m venv $VenvDir
    }
    $PythonExe = Join-Path $VenvDir "Scripts\python.exe"
    & $PythonExe -m pip install --upgrade pip
    & $PythonExe -m pip install -r (Join-Path $RepoRoot "requirements.txt")
    & $PythonExe -m pip install pyinstaller
}

Write-Host "Running PyInstaller (--onedir --windowed)..." -ForegroundColor Cyan
& $PythonExe -m PyInstaller --clean --noconfirm (Join-Path $RepoRoot "packaging\build_windows.spec")

$DistDir = Join-Path $RepoRoot "dist\TelemetryStudio"
if (-not (Test-Path (Join-Path $DistDir "TelemetryStudio.exe"))) {
    throw "Build failed: TelemetryStudio.exe not found in $DistDir"
}

Write-Host "Build succeeded: $DistDir\TelemetryStudio.exe" -ForegroundColor Green

if ($BuildInstaller) {
    $Iscc = Get-Command iscc -ErrorAction SilentlyContinue
    if (-not $Iscc) {
        $DefaultIscc = "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe"
        if (Test-Path $DefaultIscc) {
            $Iscc = $DefaultIscc
        }
    }
    if (-not $Iscc) {
        throw "Inno Setup Compiler (ISCC.exe) not found. Install Inno Setup 6 to build the installer."
    }
    Write-Host "Compiling Inno Setup installer..." -ForegroundColor Cyan
    & $Iscc (Join-Path $RepoRoot "packaging\installer.iss")
    Write-Host "Installer created in dist\installer\" -ForegroundColor Green
}
