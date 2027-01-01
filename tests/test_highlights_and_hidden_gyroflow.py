"""Unit and integration tests for hidden Windows Gyroflow CLI launch and Auto 30s Action Highlights Reel."""

from __future__ import annotations

import base64
import json
import math
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import pytest
from PySide6.QtWidgets import QApplication

from app.fit_parser import TelemetryPoint, TelemetrySeries
from app.highlights import HighlightReelConfig, generate_highlights_reel
from app.paths import get_ffmpeg_path, get_gyroflow_path, has_ffmpeg, has_gyroflow
from app.stabilizer import _build_hidden_windows_gyroflow_launch, _run_gyroflow_once
from app.timeline import Timeline
from app.ui.main_window import MainWindow
from app.video_probe import MediaInfo, probe_video


def _make_action_ride_series(duration_s: int = 180, start_ts: float = 1700000000.0) -> TelemetrySeries:
    """Create a 3-minute synthetic cycling activity with 4 distinct high-action zones."""
    pts = []
    lat = 45.0000
    lon = 6.0000
    heading_rad = 0.0
    alt = 500.0
    dist = 0.0

    for sec in range(duration_s + 1):
        # Baseline steady endurance cruising
        power = 190.0
        speed = 8.0  # ~28.8 km/h
        grade = 0.5
        hr = 138.0
        turn_rate_rad = 0.0

        # Peak 1: Sprint attack (26..34s)
        if 26 <= sec <= 34:
            power = 760.0
            speed = 13.5
            hr = 178.0

        # Peak 2: High-speed mountain descent (70..80s)
        elif 70 <= sec <= 80:
            power = 120.0
            speed = 19.5  # ~70 km/h
            grade = -7.5
            hr = 152.0

        # Peak 3: Steep climb effort (116..126s)
        elif 116 <= sec <= 126:
            power = 360.0
            speed = 4.8
            grade = 11.5
            hr = 182.0

        # Peak 4: Fast technical hairpin cornering (150..160s)
        elif 150 <= sec <= 160:
            power = 260.0
            speed = 12.0
            grade = -2.0
            hr = 166.0
            turn_rate_rad = math.radians(22.0)  # sharp 22 deg/s corner

        heading_rad += turn_rate_rad
        # Advance GPS position roughly along heading
        dlat = (speed * math.cos(heading_rad)) / 111_111.0
        dlon = (speed * math.sin(heading_rad)) / (111_111.0 * math.cos(math.radians(lat)))
        lat += dlat
        lon += dlon
        dist += speed
        alt += speed * (grade / 100.0)

        pts.append(
            TelemetryPoint(
                elapsed_s=float(sec),
                timestamp=start_ts + float(sec),
                lat=lat,
                lon=lon,
                speed_mps=speed,
                power_w=power,
                cadence_rpm=92.0,
                heart_rate_bpm=hr,
                altitude_m=alt,
                grade_pct=grade,
                distance_m=dist,
            )
        )
    return TelemetrySeries(pts)


def test_hidden_windows_gyroflow_launch_payload_encoding() -> None:
    """Verify Windows wrapper encodes exe, JSON -p preset args, and cwd cleanly without shell quoting bugs."""
    cmd = [
        r"C:\Program Files\CadenceCut\_internal\bin\gyroflow\Gyroflow.exe",
        r"D:\Ride Footage\GX010042.MP4",
        "--stdout-progress",
        "-p",
        '{"stabilization":{"smoothness":0.25},"output":{"codec":"H.265/HEVC"}}',
    ]
    cwd = r"C:\Program Files\CadenceCut\_internal\bin\gyroflow"

    with mock.patch("shutil.which", return_value=r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"):
        wrapped, env = _build_hidden_windows_gyroflow_launch(cmd, cwd, env={"PATH": "X"})

    assert wrapped[0].lower().endswith("powershell.exe")
    assert "-WindowStyle" in wrapped and "Hidden" in wrapped
    assert "-EncodedCommand" in wrapped
    assert "CC_GF_PAYLOAD" in env

    payload = json.loads(base64.b64decode(env["CC_GF_PAYLOAD"]).decode("utf-8"))
    assert payload["exe"] == cmd[0]
    assert payload["cwd"] == cwd
    assert "--stdout-progress" in payload["args"]
    assert "GX010042.MP4" in payload["args"]
    assert "H.265/HEVC" in payload["args"]

    # Decode PowerShell script and verify CreateNoWindow = $false so Gyroflow inherits the hidden console
    ps_b64 = wrapped[wrapped.index("-EncodedCommand") + 1]
    ps_script = base64.b64decode(ps_b64).decode("utf-16-le")
    assert "$si.UseShellExecute = $false" in ps_script
    assert "$si.CreateNoWindow = $false" in ps_script

    # Fallback when powershell is missing
    with mock.patch("shutil.which", return_value=None):
        raw_cmd, raw_env = _build_hidden_windows_gyroflow_launch(cmd, cwd, env={"A": "1"})
    assert raw_cmd == cmd
    assert "CC_GF_PAYLOAD" not in raw_env


@pytest.mark.skipif(os.name != "nt" or not has_gyroflow(), reason="Live Windows bundled Gyroflow check")
def test_windows_hidden_gyroflow_live_version_exec() -> None:
    """On Windows CI with bundled Gyroflow.exe, verify the hidden console wrapper runs cleanly."""
    gf_exe = get_gyroflow_path()
    rc, output = _run_gyroflow_once([gf_exe, "--version"], cwd=str(Path(gf_exe).parent))
    assert rc == 0, f"Hidden Gyroflow wrapper failed (rc={rc}): {output}"
    assert "gyroflow" in output.lower() or len(output.strip()) > 0


def test_auto_30s_highlights_from_cycling_telemetry() -> None:
    """Telemetry-driven Auto 30s Highlights should pick sprint, descent, climb, and corner peaks into ~30s."""
    start_ts = 1700000000.0
    series = _make_action_ride_series(duration_s=180, start_ts=start_ts)
    tl = Timeline()
    tl.add_clip(
        MediaInfo(
            path="/fake/GX010001.MP4",
            width=3840,
            height=2160,
            fps=30.0,
            duration=180.0,
            has_audio=True,
            video_codec="hevc",
            creation_time=datetime.fromtimestamp(start_ts, tz=timezone.utc),
        )
    )

    cfg = HighlightReelConfig(
        target_duration_s=30.0,
        cut_duration_s=3.0,
        aspect_ratio="16:9",
        transition="none",
        chronological=True,
    )
    res = generate_highlights_reel(tl, series=series, config=cfg)

    assert res.used_telemetry is True
    assert 27.0 <= res.total_duration_s <= 31.0
    assert len(res.timeline.clips) >= 8
    assert all(c.transition_in == "none" for c in res.timeline.clips)
    # Verify chronological order
    starts = [c.in_point for c in res.timeline.clips]
    assert starts == sorted(starts)

    # Confirm all 4 key action peaks (~30s sprint, ~75s descent, ~121s climb, ~155s corner) were captured
    def _covered(target_t: float) -> bool:
        return any(m.in_point - 2.0 <= target_t <= m.out_point + 2.0 for m in res.moments)

    assert _covered(30.0), f"Sprint peak missed: {res.moments}"
    assert _covered(75.0), f"Descent peak missed: {res.moments}"
    assert _covered(121.0), f"Climb peak missed: {res.moments}"
    assert _covered(155.0), f"Corner peak missed: {res.moments}"

    # Verify dissolve transitions apply to incoming clips (idx > 0) only
    cfg_dissolve = HighlightReelConfig(
        target_duration_s=24.0,
        cut_duration_s=3.0,
        transition="dissolve",
        transition_duration=0.25,
        chronological=False,
    )
    res_d = generate_highlights_reel(tl, series=series, config=cfg_dissolve)
    assert res_d.timeline.clips[0].transition_in == "none"
    assert all(c.transition_in == "dissolve" for c in res_d.timeline.clips[1:])
    # Peak-first order should sort moments descending by score
    scores = [m.score for m in res_d.moments]
    assert scores == sorted(scores, reverse=True)


@pytest.mark.skipif(not has_ffmpeg(), reason="FFmpeg not installed")
def test_auto_highlights_visual_motion_fallback_without_fit(tmp_path: Path) -> None:
    """When no .fit is loaded, Auto Highlights falls back to fast FFmpeg visual motion scoring."""
    vid = tmp_path / "motion_test.mp4"
    # Build an 18s clip: static dark frame [0..6s], fast moving testsrc2 [6..12s], static dark frame [12..18s]
    cmd = [
        get_ffmpeg_path(),
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        "color=c=0x101010:s=320x180:r=15:d=6",
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=320x180:rate=15:duration=6",
        "-f",
        "lavfi",
        "-i",
        "color=c=0x101010:s=320x180:r=15:d=6",
        "-filter_complex",
        "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]",
        "-map",
        "[v]",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        str(vid),
    ]
    subprocess.run(cmd, check=True)
    info = probe_video(vid)

    tl = Timeline()
    tl.add_clip(info)

    cfg = HighlightReelConfig(target_duration_s=6.0, cut_duration_s=3.0, aspect_ratio="16:9")
    res = generate_highlights_reel(tl, series=None, config=cfg)

    assert res.used_telemetry is False
    assert 5.0 <= res.total_duration_s <= 6.5
    assert len(res.timeline.clips) >= 2
    # Highest-scoring moment must land in the high-motion middle window [5..13s]
    top_moment = max(res.moments, key=lambda m: m.score)
    assert 5.0 <= top_moment.center_source_s <= 13.0


def test_main_window_auto_highlights_and_restore(qapp: QApplication) -> None:
    """UI round-trip: generate 30s 16:9 highlights in MainWindow, then non-destructively restore full ride."""
    win = MainWindow()
    try:
        start_ts = 1700000000.0
        win.series = _make_action_ride_series(duration_s=150, start_ts=start_ts)
        win.project.timeline.add_clip(
            MediaInfo(
                path="/fake/GX010099.MP4",
                width=3840,
                height=2160,
                fps=30.0,
                duration=150.0,
                has_audio=True,
                video_codec="hevc",
                creation_time=datetime.fromtimestamp(start_ts, tz=timezone.utc),
            )
        )
        assert len(win.project.timeline.clips) == 1
        assert win.project.timeline.total_duration() == pytest.approx(150.0, abs=0.5)

        # Switch to 9:16 first to verify Auto 30s Highlights switches back to 16:9 default
        win.inspector.set_export_mode("9:16")
        assert win.project.active_aspect == "9:16"

        # Trigger Auto-Create 30s Highlights
        win.inspector._btn_hl_build.click()
        assert win._highlights_thread is not None
        assert win._highlights_thread.wait(8000)
        qapp.processEvents()

        assert win.project.active_aspect == "16:9"
        assert len(win.project.timeline.clips) >= 8
        assert 26.0 <= win.project.timeline.total_duration() <= 31.0
        assert win.inspector._btn_hl_restore.isEnabled()

        # Restore Full Ride
        win.inspector._btn_hl_restore.click()
        qapp.processEvents()

        assert len(win.project.timeline.clips) == 1
        assert win.project.timeline.total_duration() == pytest.approx(150.0, abs=0.5)
        assert not win.inspector._btn_hl_restore.isEnabled()
    finally:
        win.close()
        qapp.processEvents()


def test_highlights_medium_presets_fades_and_start_end_logos(qapp: QApplication, tmp_path: Path) -> None:
    """Verify Strava/IG/YT Shorts presets, definable 1-3s fade-in/out, start/end logos, and live export."""
    from PySide6.QtGui import QColor, QImage
    from app.color_grader import ColorGradeSettings
    from app.exporter import ExportSettings, VideoExporter, build_ffmpeg_command
    from app.gauge_layout import GaugeLayout
    from app.highlights import HIGHLIGHT_MEDIUM_PRESETS
    from app.overlay_renderer import OverlayRenderer
    from app.timeline import IntroOutroSettings

    # 1. Verify platform medium presets exist and apply optimal duration/aspect/cut pace
    for mid in ("strava_30s", "ig_reels_20s", "ig_feed_45s", "yt_shorts_35s", "yt_recap_60s", "tiktok_15s"):
        assert mid in HIGHLIGHT_MEDIUM_PRESETS
    cfg = HighlightReelConfig()
    cfg.apply_medium("ig_reels_20s")
    assert (cfg.target_duration_s, cfg.aspect_ratio) == (20.0, "9:16")
    cfg.apply_medium("yt_shorts_35s")
    assert (cfg.target_duration_s, cfg.aspect_ratio) == (35.0, "9:16")
    cfg.apply_medium("strava_30s")
    assert (cfg.target_duration_s, cfg.aspect_ratio) == (30.0, "16:9")

    # 2. Create tiny start & end PNG logos on disk
    logo_start = tmp_path / "club_start.png"
    logo_end = tmp_path / "club_end.png"
    img_s = QImage(120, 60, QImage.Format_RGBA8888)
    img_s.fill(QColor(255, 80, 30, 255))
    assert img_s.save(str(logo_start))
    img_e = QImage(120, 60, QImage.Format_RGBA8888)
    img_e.fill(QColor(30, 180, 255, 255))
    assert img_e.save(str(logo_end))

    # 3. Verify dedicated pre-video Start Logo slate -> Fade -> Video -> Fade -> post-video End Logo slate
    #    With 2.0s intro logo + 20.0s video + 3.0s outro logo = 25.0s total output!
    io = IntroOutroSettings(
        fade_in_s=2.0,
        fade_out_s=3.0,
        intro_logo_path=str(logo_start),
        outro_logo_path=str(logo_end),
    )
    assert io.intro_slate_s() == pytest.approx(2.0)
    assert io.outro_slate_s() == pytest.approx(3.0)
    # Start logo plays [0..2.0s] BEFORE video starts; HUD is hidden (0.0) & video is black (1.0)
    assert io.intro_logo_alpha_at(1.0, 20.0) > 0.9
    assert io.hud_alpha_at(1.0, 20.0) == 0.0
    assert io.video_black_opacity_at(1.0, 20.0) == pytest.approx(1.0)
    # Middle of ride video [output_t = 12.0s -> vid_t = 10.0s]: both logos off, HUD full, video bright
    assert io.intro_logo_alpha_at(12.0, 20.0) == 0.0
    assert io.outro_logo_alpha_at(12.0, 20.0) == 0.0
    assert io.hud_alpha_at(12.0, 20.0) == pytest.approx(1.0)
    assert io.video_black_opacity_at(12.0, 20.0) == pytest.approx(0.0)
    # End logo plays [22.0..25.0s] AFTER video fades out; HUD hidden & video black
    assert io.outro_logo_alpha_at(23.5, 20.0) > 0.9
    assert io.hud_alpha_at(23.5, 20.0) == 0.0
    assert io.video_black_opacity_at(23.5, 20.0) == pytest.approx(1.0)

    layout = GaugeLayout.default_16_9()
    renderer = OverlayRenderer(layout)
    # Bounding box expands to full frame when start/end logos are active
    assert renderer.compute_overlay_bounds(640, 360, intro_outro=io) == (0, 0, 640, 360)

    b_intro = renderer.render_bumper_image(320, 180, io, timeline_time_s=1.0, total_duration_s=20.0)
    b_mid = renderer.render_bumper_image(320, 180, io, timeline_time_s=12.0, total_duration_s=20.0)
    b_outro = renderer.render_bumper_image(320, 180, io, timeline_time_s=23.5, total_duration_s=20.0)
    assert b_intro is not None and b_intro.pixelColor(160, 90).red() > 200
    assert b_mid is None
    assert b_outro is not None and b_outro.pixelColor(160, 90).blue() > 200

    # 3b. Verify Strava 30s Highlights budgets intro+outro slates inside the 30s total limit
    start_ts = 1700000000.0
    series = _make_action_ride_series(duration_s=150, start_ts=start_ts)
    tl_full = Timeline()
    tl_full.add_clip(
        MediaInfo(
            path="/fake/GX010055.MP4",
            width=3840,
            height=2160,
            fps=30.0,
            duration=150.0,
            has_audio=True,
            video_codec="hevc",
            creation_time=datetime.fromtimestamp(start_ts, tz=timezone.utc),
        )
    )
    branded_cfg = HighlightReelConfig(
        medium="strava_30s",
        target_duration_s=30.0,
        cut_duration_s=3.0,
        fade_in_s=2.0,
        fade_out_s=2.0,
        intro_logo_path=str(logo_start),
        outro_logo_path=str(logo_end),
    )
    branded_res = generate_highlights_reel(tl_full, series=series, config=branded_cfg)
    assert branded_res.timeline.intro_slate_duration() == pytest.approx(2.0)
    assert branded_res.timeline.outro_slate_duration() == pytest.approx(2.0)
    assert 27.0 <= branded_res.timeline.output_duration() <= 31.0
    assert 23.0 <= branded_res.timeline.total_duration() <= 27.0

    # 4. Verify UI medium selector updates length/aspect/button and feeds fades + logos into Timeline
    win = MainWindow()
    try:
        idx_ig = win.inspector._combo_hl_medium.findData("ig_reels_20s")
        assert idx_ig >= 0
        win.inspector._combo_hl_medium.setCurrentIndex(idx_ig)
        assert win.inspector._spin_hl_dur.value() == 20
        assert win.inspector._combo_hl_aspect.currentData() == "9:16"
        assert "20s" in win.inspector._btn_hl_build.text()

        win.inspector._spin_hl_fade_in.setValue(2.5)
        win.inspector._spin_hl_fade_out.setValue(3.0)
        win.inspector._edit_hl_intro_logo.setText(str(logo_start))
        win.inspector._chk_hl_same_logo.setChecked(False)
        win.inspector._edit_hl_outro_logo.setText(str(logo_end))
        hl_cfg = win.inspector.current_highlights_config()
        assert hl_cfg.fade_in_s == pytest.approx(2.5)
        assert hl_cfg.fade_out_s == pytest.approx(3.0)
        assert hl_cfg.intro_logo_path == str(logo_start)
        assert hl_cfg.outro_logo_path == str(logo_end)
    finally:
        win.close()
        qapp.processEvents()

    # 5. Verify FFmpeg filtergraph & live export produce exact 2s intro slate + 6s video + 3s outro slate = 11.0s!
    if has_ffmpeg():
        src_vid = tmp_path / "ride_src.mp4"
        subprocess.run(
            [
                get_ffmpeg_path(),
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=size=320x180:rate=15:duration=6",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:duration=6",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                str(src_vid),
            ],
            check=True,
        )
        info = probe_video(src_vid)
        tl = Timeline(intro_outro=io)
        tl.add_clip(info)

        out_mp4 = tmp_path / "highlights_branded.mp4"
        exp_cfg = ExportSettings(
            output_path=str(out_mp4),
            preset_id="youtube_1080p30",
            encoder_name="libx264",
            overlay_fps=5,
            use_hwaccel=False,
            custom_width=320,
            custom_height=180,
            custom_fps=15,
        )
        cmd, _, _, out_dur = build_ffmpeg_command(tl, ColorGradeSettings(), exp_cfg, layout=layout, has_overlay=True)
        assert out_dur == pytest.approx(11.0, abs=0.2)
        fc = cmd[cmd.index("-filter_complex") + 1]
        assert "fade=t=in:st=0:d=" in fc
        assert "fade=t=out:st=" in fc
        assert "color=c=black:" in fc
        assert "v_intro_slate" in fc and "v_outro_slate" in fc
        assert "concat=n=3:v=1:a=0[v_slated]" in fc
        assert "adelay=2000|2000" in fc
        assert "afade=t=in:st=0:d=" in fc
        assert "afade=t=out:st=" in fc

        res = VideoExporter(tl, layout, ColorGradeSettings(), exp_cfg).run()
        assert res.success, f"Branded highlights export failed: {res.error_message}\n{res.stderr_tail}"
        assert out_mp4.is_file() and out_mp4.stat().st_size > 1000
        out_info = probe_video(out_mp4)
        assert out_info.duration == pytest.approx(11.0, abs=0.4)

