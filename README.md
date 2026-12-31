# CadenceCut

An all-in-one, free, local Windows desktop **cycling video editor** built with Python 3.11+, PySide6 (Qt 6), `garmin-fit-sdk`, bundled Gyroflow CLI, and FFmpeg — taking raw, shaky GoPro ride footage straight to a stabilized, graded, telemetry-synced YouTube or Reels export in a single app.

## Features
- **GoPro HERO (2024) Workflow & Bundled Gyroflow CLI Stabilization**: Guided Workflow tab with **bundled Gyroflow v1.7.1 CLI** pre-tuned for unstabilized cameras like GoPro HERO (2024) (bundled `GoPro_HERO_2024_Wide` 16:9 lens profile, `0.15s` Trail / `0.25s` Mounted smoothness, FOV `1.0`, `6.0s` dynamic zoom, `120%` cap with smart `4K → 2560×1440` downscaling, ~50 Mbps H.265, and `--optical-correction` fallback) plus built-in FFmpeg 2-pass `vidstab` and **Auto-Detect Shake**.
- **Cycling Overlay Templates & Custom HUD**: Draggable/resizable telemetry gauges with 8 built-in styles including **Alpine Descent** (left-rail downhill HUD with top-left route trace, stacked MPH/KMH/PWR numerals, bottom-left elevation slope & grade), **Crit Broadcast** (radial speedometer + jet-black Power/HR meter bars), **Enduro Tactical HUD**, *Antigravity Glass*, *All-White Minimal*, *Stripped Back*, *Sports Strip*, and *Aero High-Vis* — with dynamic FTP/HR zones, Privacy-Zone route masking, and `16:9`/`9:16` presets.
- **Alpine Cinema 3D LUT, Colour Grading, Wind Cleanup & MP3 Music Mixing**: Built-in **Alpine Cinema** 3D `.cube` LUT (filmic lifted cool-slate shadows, warm olive foliage, rolled highlights) alongside GoPro colour presets, manual sliders, custom `.cube` LUT loader, wind-noise filter (`highpass=f=120,afftdn`), and MP3/WAV music mixer with independent GoPro/Music volume, looping, trim, and fade in/out.
- **Garmin / Wahoo `.fit` Telemetry & Landmark Sync Map**: Linear 1 Hz interpolation, configurable rolling smoothing (`Instant`, `3s`, `10s`), auto-highlights, and an interactive zoomable GPS Corner/Landmark Sync Mini-Map with route slider and fine nudge buttons.
- **Multi-Clip Timeline, GoPro Chapter Stitching & Full-Screen Preview**: Auto-stitches multi-chapter GoPro clips (`GX01xxxx`/`GH01xxxx`/`GOPRxxxx`), supports trimming, splitting, crossfades, speed-ramps (`0.5x`–`8x`), rear-camera PiP with horizontal flip, live FFmpeg preview playback, and Full-Screen Preview (`F11` / `Esc`).
- **Single-Pass Streaming GPU Export (HEVC Default)**: Pipes raw RGBA overlay frames straight into FFmpeg `stdin`, prioritizes hardware HEVC encoders (`hevc_nvenc`/`hevc_qsv`/`hevc_amf`/`hevc_videotoolbox` with H.264/CPU fallback), reports live progress + ETA, prevents file-size blowup with source-aware bitrate sizing, and supports 16:9, 9:16 Shorts, and Transparent Overlay-Only (WebM VP9 Alpha / ProRes 4444).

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
Every push to `main` automatically builds **`CadenceCutSetup.exe`** (with Python, PySide6, `garmin-fit-sdk`, LUTs, GoPro lens profiles, `ffmpeg.exe`/`ffprobe.exe`, and portable **`Gyroflow.exe`** already bundled) via GitHub Actions:
1. Open the **Actions** tab on GitHub and click the latest **Build Windows Installer** run.
2. Download the **`CadenceCut-Windows-Installer`** artifact and unzip **`CadenceCutSetup.exe`**.
3. Run `CadenceCutSetup.exe` — it installs without requiring admin rights and creates a **CadenceCut** desktop icon by default.

## Building Locally on Windows
`packaging\build.ps1` automatically downloads Windows `ffmpeg.exe`, `ffprobe.exe`, and portable `Gyroflow.exe` into `bin\` if they are not already present:
```powershell
.\packaging\build.ps1                           # Portable dist\CadenceCut\CadenceCut.exe
.\packaging\build.ps1 -BuildInstaller -CreateZip  # Also builds CadenceCutSetup.exe & Portable ZIP
```
