# TelemetryStudio

A modern, fast, Antigravity-styled dark-mode desktop telemetry video editor built with Python 3.11+, PySide6 (Qt 6), `garmin-fit-sdk`, and FFmpeg.

## Features
- **GoPro Hero Workflow, Bundled Gyroflow CLI & Video Stabilization**: Guided Workflow tab featuring **bundled Gyroflow CLI** (reads GoPro GPMF gyroscope metadata + official lens profiles + banked-turn or full Horizon Lock + `--optical-correction` fallback) AND built-in FFmpeg 2-pass `vidstab` (*Cycling Road Smooth 30*, *Gentle*, *HyperSmooth Standard*, *Gravel / MTB Boost*, *Fast 1-Pass Deshake*) with **Auto-Detect Shake** and hardware HEVC acceleration.
- **GoPro & Action-Cam Video Import**: Wraps `ffprobe` for metadata and automatically groups & stitches multi-chapter GoPro files (`GX01xxxx`/`GH01xxxx` and legacy `GOPRxxxx`/`GP01xxxx`) in chapter order.
- **Garmin / Wahoo `.fit` Telemetry & Landmark Sync Map**: Linear 1 Hz interpolation, configurable rolling smoothing (`Instant`, `3s`, `10s`), auto-highlights, and an interactive zoomable GPS Corner/Landmark Sync Mini-Map with route slider and fine nudge buttons.
- **Multi-Clip Timeline, Real-Time Preview & Full Screen**: Smooth real-time FFmpeg preview playback showing `xfade` transitions, clip speeds (`0.5x`–`8x`), PiP mirror flip, and toggleable Full-Screen Preview (`F11` / `Esc`).
- **Colour Grading, Wind Cleanup & MP3 Music Mixing**: GoPro presets, manual sliders, `.cube` 3D LUTs, wind-noise reduction (`highpass=f=120,afftdn`), and MP3/WAV background music import with independent GoPro/Music volume sliders, looping, trim/start timing, and fade in/out.
- **Compact Telemetry Gauges & Visual Style Presets**: Sleek, unobtrusive default gauge sizes with draggable/resizable layout, 5 clean visual presets (*Antigravity Glass*, *All-White Minimal*, *Stripped Back*, *Sports Strip*, *Aero High-Vis*), dynamic FTP/HR zones, Privacy-Zone route masking, and `16:9`/`9:16` JSON presets.
- **Single-Pass Streaming GPU Export (HEVC Default)**: Pipes raw RGBA overlay frames straight into FFmpeg `stdin`, dynamically prioritizes hardware HEVC encoders (`hevc_nvenc`/`hevc_qsv`/`hevc_amf`/`hevc_videotoolbox` with H.264/CPU fallback), reports live progress + ETA, prevents file-size blowup with source-aware bitrate sizing + live size estimate, and supports 16:9, 9:16 Shorts, and Transparent Overlay-Only (WebM VP9 Alpha / ProRes 4444).

## Development Setup
```bash
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python main.py
```

Make sure `ffmpeg` and `ffprobe` are either on your system `PATH` or placed inside `bin/` (and optional portable `Gyroflow.exe` inside `bin/gyroflow/`).

## Running Tests
```bash
pip install pytest
pytest tests/
```

## Installing on Windows (Simplest — No Setup Needed)
Every push to `main` automatically builds **`TelemetryStudioSetup.exe`** (with Python, PySide6, `garmin-fit-sdk`, LUTs, `ffmpeg.exe`/`ffprobe.exe`, and portable **`Gyroflow.exe`** already bundled) via GitHub Actions:
1. Open the **Actions** tab on GitHub and click the latest **Build Windows Installer** run.
2. Download the **`TelemetryStudio-Windows-Installer`** artifact and unzip **`TelemetryStudioSetup.exe`**.
3. Run `TelemetryStudioSetup.exe` — it installs without requiring admin rights and creates a **TelemetryStudio** desktop icon by default.

## Building Locally on Windows
`packaging\build.ps1` automatically downloads Windows `ffmpeg.exe`, `ffprobe.exe`, and portable `Gyroflow.exe` into `bin\` if they are not already present:
```powershell
.\packaging\build.ps1                           # Portable dist\TelemetryStudio\TelemetryStudio.exe
.\packaging\build.ps1 -BuildInstaller -CreateZip  # Also builds TelemetryStudioSetup.exe & Portable ZIP
```
