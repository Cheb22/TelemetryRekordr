<#
.SYNOPSIS
    Builds a distributable Windows --onedir bundle (and optional installer/ZIP) of TelemetryStudio.

.DESCRIPTION
    Automatically downloads Windows FFmpeg essentials (ffmpeg.exe + ffprobe.exe) into `bin/`
    if not already present (pass -SkipFFmpegDownload to opt out), installs Python dependencies,
    runs PyInstaller (--onedir --windowed), and optionally builds:
      - dist\TelemetryStudio-Windows-Portable.zip  (-CreateZip)
      - dist\installer\TelemetryStudioSetup.exe    (-BuildInstaller)
#>

[CmdletBinding()]
param(
    [switch]$SkipVenv,
    [switch]$SkipFFmpegDownload,
    [switch]$SkipGyroflowDownload,
    [switch]$BuildInstaller,
    [switch]$CreateZip
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..")
Set-Location $RepoRoot

Write-Host "=== TelemetryStudio Windows Build ===" -ForegroundColor Cyan

# Ensure bin/ffmpeg.exe and bin/ffprobe.exe are present
$BinDir     = Join-Path $RepoRoot "bin"
$FfmpegExe  = Join-Path $BinDir "ffmpeg.exe"
$FfprobeExe = Join-Path $BinDir "ffprobe.exe"

if (-not (Test-Path $BinDir)) {
    New-Item -ItemType Directory -Path $BinDir | Out-Null
}

if ((-not (Test-Path $FfmpegExe) -or -not (Test-Path $FfprobeExe)) -and -not $SkipFFmpegDownload) {
    Write-Host "Downloading Windows FFmpeg release binaries into bin\..." -ForegroundColor Cyan
    $TempZip = Join-Path $env:TEMP "telemetry_studio_ffmpeg.zip"
    $TempExtract = Join-Path $env:TEMP "telemetry_studio_ffmpeg_extract"
    if (Test-Path $TempExtract) { Remove-Item -Recurse -Force $TempExtract }

    $Urls = @(
        "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip",
        "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip"
    )
    $Downloaded = $false
    foreach ($Url in $Urls) {
        try {
            Write-Host "  Fetching $Url ..."
            Invoke-WebRequest -Uri $Url -OutFile $TempZip -UseBasicParsing
            $Downloaded = $true
            break
        } catch {
            Write-Warning "Failed to download from ${Url}: $_"
        }
    }

    if (-not $Downloaded) {
        throw "Could not download FFmpeg automatically. Place ffmpeg.exe and ffprobe.exe into bin\ manually."
    }

    Expand-Archive -Path $TempZip -DestinationPath $TempExtract -Force
    $FoundFfmpeg  = Get-ChildItem -Path $TempExtract -Filter "ffmpeg.exe"  -Recurse | Select-Object -First 1
    $FoundFfprobe = Get-ChildItem -Path $TempExtract -Filter "ffprobe.exe" -Recurse | Select-Object -First 1

    if (-not $FoundFfmpeg -or -not $FoundFfprobe) {
        throw "Downloaded FFmpeg archive did not contain both ffmpeg.exe and ffprobe.exe."
    }

    Copy-Item $FoundFfmpeg.FullName  -Destination $FfmpegExe  -Force
    Copy-Item $FoundFfprobe.FullName -Destination $FfprobeExe -Force
    Remove-Item -Force $TempZip -ErrorAction SilentlyContinue
    Remove-Item -Recurse -Force $TempExtract -ErrorAction SilentlyContinue
    Write-Host "Extracted ffmpeg.exe and ffprobe.exe into bin\" -ForegroundColor Green
} elseif ((Test-Path $FfmpegExe) -and (Test-Path $FfprobeExe)) {
    Write-Host "Using existing FFmpeg binaries in bin\" -ForegroundColor Green
} else {
    Write-Warning "Continuing without bundled FFmpeg (runtime will fall back to system PATH)."
}

# Ensure portable Gyroflow CLI is present in bin/gyroflow/
$GyroflowDir = Join-Path $BinDir "gyroflow"
$GyroflowExe = Join-Path $GyroflowDir "Gyroflow.exe"

if (-not (Test-Path $GyroflowExe) -and -not $SkipGyroflowDownload) {
    Write-Host "Downloading portable Windows Gyroflow CLI into bin\gyroflow\..." -ForegroundColor Cyan
    $GfZip = Join-Path $env:TEMP "telemetry_studio_gyroflow.zip"
    $GfExtract = Join-Path $env:TEMP "telemetry_studio_gyroflow_extract"
    if (Test-Path $GfExtract) { Remove-Item -Recurse -Force $GfExtract }
    if (Test-Path $GyroflowDir) { Remove-Item -Recurse -Force $GyroflowDir }

    $GfUrls = @(
        "https://github.com/gyroflow/gyroflow/releases/download/v1.7.1/Gyroflow-windows64.zip",
        "https://github.com/gyroflow/gyroflow/releases/latest/download/Gyroflow-windows64.zip"
    )
    $GfDownloaded = $false
    foreach ($Url in $GfUrls) {
        try {
            Write-Host "  Fetching $Url ..."
            Invoke-WebRequest -Uri $Url -OutFile $GfZip -UseBasicParsing
            $GfDownloaded = $true
            break
        } catch {
            Write-Warning "Failed to download Gyroflow from ${Url}: $_"
        }
    }

    if ($GfDownloaded) {
        Expand-Archive -Path $GfZip -DestinationPath $GfExtract -Force
        $FoundGf = Get-ChildItem -Path $GfExtract -Filter "Gyroflow.exe" -Recurse | Select-Object -First 1
        if (-not $FoundGf) {
            throw "Downloaded Gyroflow archive did not contain Gyroflow.exe."
        }
        New-Item -ItemType Directory -Path $GyroflowDir -Force | Out-Null
        Copy-Item -Path (Join-Path $FoundGf.DirectoryName "*") -Destination $GyroflowDir -Recurse -Force
        Remove-Item -Force $GfZip -ErrorAction SilentlyContinue
        Remove-Item -Recurse -Force $GfExtract -ErrorAction SilentlyContinue
        Write-Host "Extracted portable Gyroflow CLI into bin\gyroflow\" -ForegroundColor Green
    } else {
        Write-Warning "Could not download Gyroflow automatically; build will continue with FFmpeg vidstab."
    }
} elseif (Test-Path $GyroflowExe) {
    Write-Host "Using existing Gyroflow CLI in bin\gyroflow\" -ForegroundColor Green
} else {
    Write-Warning "Skipping bundled Gyroflow CLI (-SkipGyroflowDownload)."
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

if (Test-Path $GyroflowExe) {
    $BundledGf = Join-Path $DistDir "_internal\bin\gyroflow\Gyroflow.exe"
    if (Test-Path $BundledGf) {
        Write-Host "Verified bundled Gyroflow CLI: $BundledGf" -ForegroundColor Green
    } else {
        Write-Warning "Expected bundled Gyroflow CLI at $BundledGf"
    }
}

Write-Host "Build succeeded: $DistDir\TelemetryStudio.exe" -ForegroundColor Green

if ($CreateZip) {
    $ZipPath = Join-Path $RepoRoot "dist\TelemetryStudio-Windows-Portable.zip"
    if (Test-Path $ZipPath) { Remove-Item -Force $ZipPath }
    Write-Host "Creating portable ZIP archive at $ZipPath..." -ForegroundColor Cyan
    Compress-Archive -Path "$DistDir\*" -DestinationPath $ZipPath -CompressionLevel Optimal
    Write-Host "Portable ZIP created: $ZipPath" -ForegroundColor Green
}

if ($BuildInstaller) {
    $IsccCmd = Get-Command iscc -ErrorAction SilentlyContinue
    $IsccPath = $null
    if ($IsccCmd) {
        $IsccPath = $IsccCmd.Source
    } else {
        $DefaultIscc = "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe"
        if (Test-Path $DefaultIscc) {
            $IsccPath = $DefaultIscc
        }
    }
    if (-not $IsccPath) {
        throw "Inno Setup Compiler (ISCC.exe) not found. Install Inno Setup 6 to build the installer."
    }
    Write-Host "Compiling Inno Setup installer..." -ForegroundColor Cyan
    & $IsccPath (Join-Path $RepoRoot "packaging\installer.iss")
    $SetupExe = Join-Path $RepoRoot "dist\installer\TelemetryStudioSetup.exe"
    if (-not (Test-Path $SetupExe)) {
        throw "Installer build failed: $SetupExe not found."
    }
    Write-Host "Installer created: $SetupExe" -ForegroundColor Green
}
