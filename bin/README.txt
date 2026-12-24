Place Windows FFmpeg binaries in this folder before running `packaging\build.ps1`:

  bin\ffmpeg.exe
  bin\ffprobe.exe

Recommended builds:
  - https://www.gyan.dev/ffmpeg/builds/ (ffmpeg-release-essentials.zip)
  - https://github.com/BtbN/FFmpeg-Builds/releases

At runtime, TelemetryStudio checks `<app>/bin/` first and automatically falls back
to `ffmpeg` / `ffprobe` on the system PATH.
