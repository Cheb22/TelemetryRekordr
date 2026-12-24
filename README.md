# TelemetryStudio

A modern, fast, dark-mode desktop alternative to Garmin VIRB Edit built with Python 3.11+, PySide6 (Qt 6), `garmin-fit-sdk`, and FFmpeg.

## Features
- **GoPro & Action-Cam Video Import**: Wraps `ffprobe` for metadata and automatically groups & stitches multi-chapter GoPro files (`GX01xxxx`/`GH01xxxx` and legacy `GOPRxxxx`/`GP01xxxx`) in chapter order.
- **Garmin / Wahoo `.fit` Telemetry**: Linear 1 Hz interpolation, configurable rolling smoothing (`Instant`, `3s`, `10s`) for power/speed/grade, graceful missing-sensor handling, and automatic highlight detection (Peak Power, Top Speed, Steepest Grade).
- **Multi-Clip Timeline & Multi-Cam PiP**: Trim, split at playhead, reorder, delete, apply transitions (`xfade`/`acrossfade`), change clip speed (`0.5x`–`8x`) with exact `.fit` UTC timestamp synchronization, and overlay a timestamp-aligned rear/PiP camera with horizontal mirror flip.
- **GoPro Colour Grading & Wind-Noise Cleanup**: Built-in presets (*GoPro Vibrant*, *Flat-to-Pop*, *Golden Hour*, *Cool Cinematic*, *High Contrast*), manual sliders, `.cube` 3D LUT loader (with bundled starter LUTs in `assets/luts/`), live Before/After preview, and FFmpeg wind-noise reduction (`highpass=f=120,afftdn`).
- **Interactive Telemetry Overlays**: Draggable & corner-resizable gauges with alignment snap guides, separate `16:9` and `9:16` JSON presets, dynamic FTP Power & Max HR zone colours, Privacy-Zone masked Route Mini-Map, Elevation Profile, and Custom PNG Logo/Watermark.
- **Single-Pass Streaming GPU Export**: Pipes raw RGBA overlay frames straight into FFmpeg `stdin` via a bounded producer/consumer queue (no PNG sequences on disk), dynamically detects available GPU encoders (`h264_nvenc`, `hevc_nvenc`, `h264_qsv`, `h264_amf`, `h264_videotoolbox`, CPU `libx264`), supports YouTube 16:9 (1080p60/1440p60/4K60), 9:16 Vertical Shorts/Reels, and Transparent Overlay-Only (WebM VP9 Alpha / ProRes 4444), with automatic fallback to `libx264` if a GPU encoder fails.

## Development Setup
```bash
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python main.py
```

Make sure `ffmpeg` and `ffprobe` are either on your system `PATH` or placed inside `bin/`.

## Running Tests
```bash
pip install pytest
pytest tests/
```

## Installing on Windows (Simplest — No Setup Needed)
Every push to `main` automatically builds **`TelemetryStudioSetup.exe`** (with Python, PySide6, `garmin-fit-sdk`, LUTs, and `ffmpeg.exe`/`ffprobe.exe` already bundled) via GitHub Actions:
1. Open the **Actions** tab on GitHub and click the latest **Build Windows Installer** run.
2. Download the **`TelemetryStudio-Windows-Installer`** artifact and unzip **`TelemetryStudioSetup.exe`**.
3. Run `TelemetryStudioSetup.exe` — it installs without requiring admin rights and creates a **TelemetryStudio** desktop icon by default.

## Building Locally on Windows
`packaging\build.ps1` automatically downloads Windows `ffmpeg.exe` and `ffprobe.exe` into `bin/` if they are not already present:
```powershell
.\packaging\build.ps1                           # Portable dist\TelemetryStudio\TelemetryStudio.exe
.\packaging\build.ps1 -BuildInstaller -CreateZip  # Also builds TelemetryStudioSetup.exe & Portable ZIP
```
