"""Tests for v2 improvements: streaming preview + transitions, live export progress, source-aware sizing, and SyncMapWidget."""

from __future__ import annotations

import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from PySide6.QtGui import QColor, QImage

from app.color_grader import ColorGradeSettings
from app.exporter import (
    ExportProgress,
    ExportSettings,
    VideoExporter,
    compute_target_bitrate_kbps,
    estimate_export_size_mb,
    parse_ffmpeg_progress_line,
)
from app.fit_parser import TelemetryPoint, TelemetrySeries
from app.gauge_layout import GaugeLayout
from app.paths import get_ffmpeg_path, has_ffmpeg
from app.timeline import Timeline
from app.ui.main_window import MainWindow
from app.ui.sync_map_widget import SyncMapWidget
from app.ui.workers import (
    PreviewStreamThread,
    blend_transition_frames,
    build_preview_stream_command,
)
from app.video_probe import MediaInfo, probe_video


def _make_clip(path: Path, color: str, duration: float = 1.5) -> MediaInfo:
    ffmpeg = get_ffmpeg_path()
    res = subprocess.run(
        [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"color=c={color}:s=320x180:r=24:d={duration}",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:duration={duration}",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    return probe_video(path)


def test_parse_ffmpeg_progress_lines_cr_and_keyval():
    t, spd = parse_ffmpeg_progress_line("out_time_us=12500000")
    assert t == pytest.approx(12.5)
    assert spd is None

    t2, spd2 = parse_ffmpeg_progress_line("out_time_ms=4250000")
    assert t2 == pytest.approx(4.25)

    t3, spd3 = parse_ffmpeg_progress_line("out_time=00:01:05.500000")
    assert t3 == pytest.approx(65.5)

    t4, spd4 = parse_ffmpeg_progress_line(
        "frame=  180 fps= 62 q=24.0 size=    5120kB time=00:00:06.00 bitrate=6990.5kbits/s speed=2.05x"
    )
    assert t4 == pytest.approx(6.0)
    assert spd4 == pytest.approx(2.05)


def test_source_aware_bitrate_prevents_file_size_blowup():
    # Simulate a 3.76 GB 20-minute 4K60 GoPro clip (~26.9 Mbps source bitrate)
    t0 = datetime(2026, 7, 1, 9, 0, 0, tzinfo=timezone.utc)
    dur_s = 1200.0
    src_bytes = int(3.76 * 1024 * 1024 * 1024)
    src_bps = int((src_bytes * 8.0) / dur_s)

    info = MediaInfo(
        path="GX010001.MP4",
        width=3840,
        height=2160,
        fps=60.0,
        duration=dur_s,
        has_audio=True,
        video_codec="hevc",
        audio_codec="aac",
        creation_time=t0,
        file_size=src_bytes,
        bit_rate=src_bps,
    )
    tl = Timeline()
    tl.add_clip(info)

    # Balanced (match_source) 4K60 H.264 should be <= source file size (~3.3 GB vs 3.76 GB)
    s_match = ExportSettings(
        output_path="out.mp4",
        preset_id="youtube_4k60",
        encoder_name="h264_nvenc",
        quality_mode="match_source",
    )
    src_mb, est_mb, kbps_h264 = estimate_export_size_mb(tl, s_match)
    assert src_mb == pytest.approx(3.76 * 1024, rel=0.02)
    assert est_mb <= src_mb

    # Compact should be clearly smaller than match_source
    s_compact = ExportSettings(
        output_path="out.mp4",
        preset_id="youtube_4k60",
        encoder_name="h264_nvenc",
        quality_mode="compact",
    )
    _, est_compact_mb, kbps_compact = estimate_export_size_mb(tl, s_compact)
    assert est_compact_mb < est_mb * 0.75
    assert kbps_compact < kbps_h264

    # HEVC encoder should target lower bitrate than H.264 for same quality mode
    s_hevc = ExportSettings(
        output_path="out.mp4",
        preset_id="youtube_4k60",
        encoder_name="hevc_nvenc",
        quality_mode="match_source",
    )
    kbps_hevc = compute_target_bitrate_kbps(tl, s_hevc, 3840, 2160, 60)
    assert kbps_hevc < kbps_h264

    # Match source resolution & fps preset inherits 3840x2160 @ 60fps
    s_src_fmt = ExportSettings(output_path="out.mp4", preset_id="match_source_16_9")
    assert s_src_fmt.resolved_dimensions(timeline=tl) == (3840, 2160)
    assert s_src_fmt.resolved_fps(timeline=tl) == 60


def test_transition_at_and_frame_blending(qapp):
    t0 = datetime(2026, 7, 1, 9, 0, 0, tzinfo=timezone.utc)
    m1 = MediaInfo("a.mp4", 320, 180, 30.0, 4.0, False, "h264", creation_time=t0)
    m2 = MediaInfo("b.mp4", 320, 180, 30.0, 4.0, False, "h264", creation_time=t0 + timedelta(seconds=4))
    tl = Timeline()
    tl.add_clip(m1)
    tl.add_clip(m2, transition_in="fade", transition_duration=1.0)

    # Overlap is [3.0, 4.0]
    assert tl.transition_at(1.0) is None
    tb = tl.transition_at(3.5)
    assert tb is not None
    assert tb.transition == "fade"
    assert tb.progress == pytest.approx(0.5)

    red = QImage(64, 36, QImage.Format_RGB888)
    red.fill(QColor(240, 0, 0))
    blue = QImage(64, 36, QImage.Format_RGB888)
    blue.fill(QColor(0, 0, 240))

    for mode in ("fade", "fadeblack", "wipeleft", "smoothright", "circleopen"):
        blended = blend_transition_frames(red, blue, mode, 0.5)
        assert blended.width() == 64 and blended.height() == 36
    # Midpoint crossfade of red + blue should have both R and B channels ~120
    mid = blend_transition_frames(red, blue, "fade", 0.5).pixelColor(32, 18)
    assert 90 <= mid.red() <= 150
    assert 90 <= mid.blue() <= 150


@pytest.mark.skipif(not has_ffmpeg(), reason="FFmpeg binary required for live preview & progress tests")
def test_live_streaming_preview_with_transition_and_export_progress(qapp, tmp_path: Path):
    m1 = _make_clip(tmp_path / "red.mp4", "red", duration=1.5)
    m2 = _make_clip(tmp_path / "blue.mp4", "blue", duration=1.5)

    tl = Timeline()
    tl.add_clip(m1)
    tl.add_clip(m2, transition_in="fade", transition_duration=0.5)
    # Total duration = 2.5s

    # 1. Verify PreviewStreamThread streams multiple real frames across the fade transition
    cmd, sw, sh, rem = build_preview_stream_command(tl, start_time_s=0.5, width=320, height=180, fps=15)
    assert "-ss" in cmd and "xfade=transition=fade" in cmd[cmd.index("-filter_complex") + 1]
    assert (sw, sh) == (320, 180)
    assert rem == pytest.approx(2.0)

    received: list[tuple[float, QImage]] = []
    stream = PreviewStreamThread(
        timeline=tl,
        start_time_s=0.5,
        preview_w=320,
        preview_h=180,
        color_settings=ColorGradeSettings(),
        fps=15,
    )
    stream.frame_ready.connect(lambda t, raw, graded: received.append((t, graded)))
    stream.start()
    assert stream.wait(10000) is True
    qapp.processEvents()
    assert len(received) >= 8
    assert received[-1][0] > received[0][0]

    # 2. Verify live export emits real intermediate progress updates (>0% before 100%)
    out_mp4 = tmp_path / "progress_test.mp4"
    settings = ExportSettings(
        output_path=str(out_mp4),
        preset_id="youtube_1080p30",
        encoder_name="libx264",
        quality_mode="match_source",
        overlay_fps=10,
        use_hwaccel=False,
        custom_width=320,
        custom_height=180,
        custom_fps=24,
    )
    exporter = VideoExporter(
        timeline=tl,
        layout=GaugeLayout.default_16_9(),
        color_settings=ColorGradeSettings(),
        export_settings=settings,
        series=None,
    )
    progress_events: list[ExportProgress] = []
    res = exporter.run(progress_cb=progress_events.append)
    assert res.success is True, res.stderr_tail
    assert len(progress_events) >= 2
    assert any(0.0 < p.fraction < 1.0 for p in progress_events)
    assert progress_events[-1].fraction == pytest.approx(1.0)


def test_sync_map_widget_corner_alignment_and_nudges(qapp):
    # L-shaped route with a sharp 90-degree corner at t=10s
    base_ts = 1_700_000_000.0
    pts = []
    for i in range(21):
        if i <= 10:
            lat = 51.5000 + i * 0.0005
            lon = -0.1000
        else:
            lat = 51.5050
            lon = -0.1000 + (i - 10) * 0.0005
        pts.append(
            TelemetryPoint(
                elapsed_s=float(i),
                timestamp=base_ts + i,
                lat=lat,
                lon=lon,
                speed_mps=10.0,
                power_w=250.0,
                grade_pct=2.0,
                distance_m=i * 50.0,
            )
        )
    series = TelemetrySeries(pts)

    win = MainWindow()
    win.series = series
    win.inspector.set_sync_map_series(series)
    win.project.timeline.add_clip(
        MediaInfo(
            path="ride.mp4",
            width=1920,
            height=1080,
            fps=30.0,
            duration=30.0,
            has_audio=False,
            video_codec="h264",
            creation_time=datetime.fromtimestamp(base_ts, tz=timezone.utc),
        )
    )

    # Playhead at 4.0s; user drags SyncMap route slider to corner at 10.0s -> offset becomes +6.0s
    win._playhead = 4.0
    win.inspector.sync_map._slider_route.setValue(5000)  # 50% of 20s = 10.0s
    qapp.processEvents()
    assert win.project.timeline.telemetry_offset_s == pytest.approx(6.0, abs=0.15)

    # Nudge +0.2s and -1.0s
    win.inspector.sync_map.offset_nudge_requested.emit(0.2)
    assert win.project.timeline.telemetry_offset_s == pytest.approx(6.2, abs=0.15)
    win.inspector.sync_map.offset_nudge_requested.emit(-1.0)
    assert win.project.timeline.telemetry_offset_s == pytest.approx(5.2, abs=0.15)

    # Zoom toggle on SyncMapWidget renders without error
    win.inspector.sync_map._on_zoom_clicked(12.0)
    win.inspector.sync_map.repaint()
    qapp.processEvents()
    win.close()
