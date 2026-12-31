"""Tests for paths, logging, .tstudio project round-trip, and headless dark-mode MainWindow launch."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from app.logging_setup import setup_logging
from app.paths import get_app_data_dir, get_luts_dir
from app.project import StudioProject
from app.ui.main_window import MainWindow
from app.ui.theme import apply_dark_theme
from app.video_probe import MediaInfo


def test_paths_and_rotating_logging(tmp_path: Path):
    data_dir = get_app_data_dir(override=tmp_path / "TelemetryStudio")
    assert data_dir.is_dir()

    log_path = setup_logging(app_data_dir=data_dir, install_hooks=False)
    assert log_path.is_file()
    assert log_path.name == "app.log"
    assert get_luts_dir().is_dir()


def test_project_tstudio_roundtrip(tmp_path: Path):
    proj = StudioProject()
    proj.fit_path = "/data/ride.fit"
    proj.active_aspect = "9:16"
    proj.color_settings.apply_preset("cool_cinematic")
    proj.color_settings.wind_noise_reduction = True
    proj.layout_9_16.ftp_watts = 285
    proj.timeline.telemetry_offset_s = -1.5
    proj.timeline.add_clip(
        MediaInfo(
            path="/clips/GX010010.MP4",
            width=3840,
            height=2160,
            fps=60.0,
            duration=45.0,
            has_audio=True,
            video_codec="hevc",
            audio_codec="aac",
            creation_time=datetime(2026, 8, 10, 7, 30, 0, tzinfo=timezone.utc),
        )
    )

    saved = proj.save(tmp_path / "demo.tstudio")
    loaded = StudioProject.load(saved)

    assert loaded.fit_path == "/data/ride.fit"
    assert loaded.active_aspect == "9:16"
    assert loaded.color_settings.preset == "cool_cinematic"
    assert loaded.color_settings.wind_noise_reduction is True
    assert loaded.layout_9_16.ftp_watts == 285
    assert loaded.timeline.telemetry_offset_s == -1.5
    assert len(loaded.timeline.clips) == 1
    assert loaded.timeline.clips[0].source_path == "/clips/GX010010.MP4"


def test_main_window_launches_cleanly_in_dark_mode(qapp):
    apply_dark_theme(qapp)
    win = MainWindow()
    win.show()
    qapp.processEvents()

    assert win.isVisible()
    assert "TelemetryStudio" in win.windowTitle()
    assert win.inspector.count() == 4
    assert win.inspector.tabText(0) == "Workflow"
    assert win.inspector.tabText(1) == "Telemetry & Sync"
    assert win.inspector.tabText(2) == "Colour & Audio"
    assert win.inspector.tabText(3) == "Export"

    # Switch between 9:16, Overlay Alpha, and 16:9 modes without errors
    win.inspector._set_export_mode("9:16")
    qapp.processEvents()
    assert win.project.active_aspect == "9:16"

    win.inspector._set_export_mode("overlay_only")
    qapp.processEvents()
    assert win._transparent_preview is True

    win.inspector._set_export_mode("16:9")
    qapp.processEvents()
    assert win.project.active_aspect == "16:9"

    win.close()
    qapp.processEvents()
