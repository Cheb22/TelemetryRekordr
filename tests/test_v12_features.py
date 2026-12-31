"""Unit and live FFmpeg integration tests for v1.2 / v1.3 features:
- GoPro-like 2-pass vidstab & 1-pass deshake stabilization with default HEVC hwaccel
- HEVC hardware encoder prioritization
- Compact default gauge sizes + 5 Antigravity & minimal overlay presets
- Full-screen toggleable preview
- MP3 audio track import & mixing with GoPro camera audio
"""

from __future__ import annotations

import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.color_grader import ColorGradeSettings
from app.exporter import ExportSettings, VideoExporter, build_ffmpeg_command
from app.fit_parser import TelemetryPoint, TelemetrySeries
from app.gauge_layout import OVERLAY_THEMES, STRIPPED_BACK_GAUGES, GaugeLayout
from app.overlay_renderer import OverlayRenderer
from app.paths import get_ffmpeg_path, has_ffmpeg
from app.project import StudioProject
from app.stabilizer import (
    StabilizationSettings,
    build_stabilize_video_filter,
    build_vidstab_detect_command,
    parse_stabilization_filters,
)
from app.timeline import AudioTrack, Timeline
from app.ui.main_window import MainWindow
from app.video_probe import (
    MediaInfo,
    parse_encoders_output,
    preferred_hevc_encoder,
    probe_audio,
    probe_video,
)


def test_compact_default_metric_sizes_and_style_presets(qapp):
    l16 = GaugeLayout.default_16_9()
    assert l16.theme == "antigravity"
    # Compact metrics leave generous video area (much smaller than original 0.17 height)
    assert l16.gauges["speed"].height <= 0.12
    assert l16.gauges["power"].width <= 0.115
    assert l16.gauges["route_map"].width <= 0.14
    assert l16.gauges["elevation_profile"].height <= 0.13

    # Stripped Back preset hides secondary clutter & keeps core ride metrics
    l16.apply_style_preset("stripped_back", update_visibility=True)
    assert l16.theme == "stripped_back"
    visible_kinds = {g.kind for g in l16.visible_gauges()}
    assert visible_kinds == STRIPPED_BACK_GAUGES

    # All-White Minimal & Stripped Back render cleanly with transparent (boxless) card corners
    base_ts = 1_700_000_000.0
    series = TelemetrySeries(
        [
            TelemetryPoint(
                elapsed_s=float(i),
                timestamp=base_ts + i,
                lat=51.5 + i * 0.0005,
                lon=-0.1 + i * 0.0004,
                speed_mps=10.5,
                power_w=280.0,
                cadence_rpm=90.0,
                heart_rate_bpm=158.0,
                altitude_m=100.0 + i * 2.0,
                grade_pct=5.2,
                distance_m=i * 50.0,
            )
            for i in range(10)
        ]
    )
    sample = series.sample_at(5.0, smoothing="3s")
    for theme_id in OVERLAY_THEMES:
        l16.apply_style_preset(theme_id, update_visibility=True)
        renderer = OverlayRenderer(layout=l16, series=series)
        tile = renderer.render_single_gauge(l16.gauges["speed"], sample, 160, 96)
        assert not tile.isNull()
        # Interior background pixel (away from text & rounded corners) is transparent in boxless / circular themes
        bg_alpha = tile.pixelColor(145, 18).alpha()
        if theme_id in ("pure_white", "stripped_back", "alpine_descent", "crit_broadcast"):
            assert bg_alpha == 0
        else:
            assert bg_alpha > 100


def test_stabilization_presets_hevc_hwaccel_and_filter_building(tmp_path: Path):
    has_vs, has_ds = parse_stabilization_filters(
        " ... vidstabdetect V->V\n ... vidstabtransform V->V\n ... deshake V->V\n"
    )
    assert has_vs is True and has_ds is True

    stab = StabilizationSettings()
    stab.apply_preset("hypersmooth")
    assert stab.enabled is True
    assert stab.engine == "vidstab"
    assert stab.optzoom == 2
    assert stab.sharpen is True
    assert stab.use_hevc_hwaccel is True

    trf = tmp_path / "stab_clip.trf"
    cmd1 = build_vidstab_detect_command("ride.mp4", 5.0, 20.0, trf, stab, ffmpeg_bin="ffmpeg")
    assert "-hwaccel" in cmd1 and cmd1[cmd1.index("-hwaccel") + 1] == "auto"
    assert cmd1.index("-hwaccel") < cmd1.index("-i")
    assert "-ss" in cmd1 and "-t" in cmd1
    vf1 = cmd1[cmd1.index("-vf") + 1]
    assert "vidstabdetect=" in vf1 and "shakiness=8" in vf1

    # Can disable hwaccel explicitly for CPU fallback
    cmd1_cpu = build_vidstab_detect_command(
        "ride.mp4", 5.0, 20.0, trf, stab, ffmpeg_bin="ffmpeg", use_hwaccel=False
    )
    assert "-hwaccel" not in cmd1_cpu

    flt2 = build_stabilize_video_filter(stab, trf_path=trf)
    assert "vidstabtransform=" in flt2
    assert "optzoom=2" in flt2
    assert "unsharp=" in flt2

    stab_fast = StabilizationSettings()
    stab_fast.apply_preset("deshake_fast")
    flt_fast = build_stabilize_video_filter(stab_fast)
    assert "deshake=" in flt_fast


def test_hevc_encoder_priority_and_inspector_default(qapp):
    sample_stdout = """
 Encoders:
 V..... = Video
 ------
 V..... libx264              libx264 H.264
 V..... libx265              libx265 HEVC
 V....D h264_nvenc           NVIDIA NVENC H.264
 V....D hevc_nvenc           NVIDIA NVENC HEVC
 V..... h264_qsv             Intel QSV H.264
 V..... hevc_qsv             Intel QSV HEVC
"""
    detected = parse_encoders_output(sample_stdout)
    names = [e.name for e in detected]
    # HEVC hardware encoders must come first before H.264 hardware encoders
    assert names[:2] == ["hevc_nvenc", "hevc_qsv"]
    assert preferred_hevc_encoder(detected) == "hevc_nvenc"

    win = MainWindow()
    win.inspector.set_available_encoders(detected)
    assert win.inspector.current_export_settings().encoder_name == "hevc_nvenc"
    win.close()


def test_no_direct_legacy_brand_references_in_repo():
    root = Path(__file__).resolve().parent.parent
    forbidden = "v" + "i" + "r" + "b"
    targets = list((root / "app").rglob("*.py")) + [root / "README.md"]
    hits = []
    for path in targets:
        text = path.read_text(encoding="utf-8", errors="ignore").lower()
        if forbidden in text:
            hits.append(str(path.relative_to(root)))
    assert hits == [], f"Unexpected references found in: {hits}"


def test_mp3_audio_mix_command_and_project_roundtrip(tmp_path: Path):
    t0 = datetime(2026, 7, 1, 9, 0, 0, tzinfo=timezone.utc)
    tl = Timeline(gopro_audio_volume=0.75)
    tl.add_clip(
        MediaInfo("gopro.mp4", 1920, 1080, 30.0, 30.0, True, "h264", "aac", creation_time=t0)
    )
    tl.audio_track = AudioTrack(
        source_path="soundtrack.mp3",
        duration=120.0,
        enabled=True,
        start_offset_s=2.0,
        trim_in_s=10.0,
        volume=0.40,
        loop=True,
        fade_in_s=1.5,
        fade_out_s=2.0,
    )

    exp = ExportSettings(output_path="out.mp4", preset_id="youtube_1080p30", encoder_name="libx264")
    cmd, _, _, _ = build_ffmpeg_command(tl, ColorGradeSettings(wind_noise_reduction=True), exp, has_overlay=False, ffmpeg_bin="ffmpeg")
    assert "-stream_loop" in cmd and "-1" in cmd
    assert "soundtrack.mp3" in cmd
    fc = cmd[cmd.index("-filter_complex") + 1]
    assert "highpass=f=120,afftdn,volume=0.750" in fc
    assert "atrim=start=10.0000" in fc
    assert "afade=t=in:st=0:d=1.500" in fc
    assert "afade=t=out:" in fc
    assert "volume=0.400" in fc
    assert "adelay=2000|2000" in fc
    assert "amix=inputs=2:duration=first:dropout_transition=2:normalize=0,alimiter=limit=0.95" in fc

    # Round-trip project with stabilization, theme, and audio track
    proj = StudioProject(timeline=tl)
    proj.stabilization.apply_preset("boost")
    proj.layout_16_9.apply_style_preset("pure_white")
    saved = proj.save(tmp_path / "v13.tstudio")
    loaded = StudioProject.load(saved)
    assert loaded.stabilization.enabled is True
    assert loaded.stabilization.preset == "boost"
    assert loaded.stabilization.use_hevc_hwaccel is True
    assert loaded.layout_16_9.theme == "pure_white"
    assert loaded.timeline.gopro_audio_volume == pytest.approx(0.75)
    assert loaded.timeline.audio_track is not None
    assert loaded.timeline.audio_track.source_path == "soundtrack.mp3"
    assert loaded.timeline.audio_track.volume == pytest.approx(0.40)


def test_fullscreen_preview_toggle(qapp):
    win = MainWindow()
    win.show()
    qapp.processEvents()

    assert win._is_preview_fullscreen is False
    assert win.timeline_widget.isVisible()
    assert win.inspector.isVisible()

    # Toggle full screen ON
    win.set_preview_fullscreen(True)
    qapp.processEvents()
    assert win._is_preview_fullscreen is True
    assert not win.timeline_widget.isVisible()
    assert not win.inspector.isVisible()
    assert win.preview_canvas._is_fullscreen is True

    # Escape exits full screen cleanly and restores workspace panels
    win._on_escape_pressed()
    qapp.processEvents()
    assert win._is_preview_fullscreen is False
    assert win.timeline_widget.isVisible()
    assert win.inspector.isVisible()
    assert win.preview_canvas._is_fullscreen is False

    win.close()


@pytest.mark.skipif(not has_ffmpeg(), reason="FFmpeg required for live stabilization + MP3 mix test")
def test_live_2pass_stabilization_and_mp3_mix_export(qapp, tmp_path: Path):
    ffmpeg = get_ffmpeg_path()

    # 1. Generate synthetic 1.5s GoPro clip with audio
    src_mp4 = tmp_path / "gopro_shaky.mp4"
    r1 = subprocess.run(
        [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=24:duration=1.5",
            "-f", "lavfi", "-i", "sine=frequency=330:duration=1.5",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
            str(src_mp4),
        ],
        capture_output=True, text=True, check=False,
    )
    assert r1.returncode == 0, r1.stderr

    # 2. Generate synthetic 2.0s MP3 music track
    music_mp3 = tmp_path / "music.mp3"
    r2 = subprocess.run(
        [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "sine=frequency=523:duration=2.0",
            "-c:a", "libmp3lame", "-b:a", "128k",
            str(music_mp3),
        ],
        capture_output=True, text=True, check=False,
    )
    assert r2.returncode == 0, r2.stderr

    # Verify probe_audio reads MP3 cleanly
    aud_info = probe_audio(music_mp3)
    assert aud_info.duration >= 1.8

    tl = Timeline(gopro_audio_volume=0.80)
    tl.add_clip(probe_video(src_mp4))
    tl.audio_track = AudioTrack(
        source_path=str(music_mp3),
        duration=aud_info.duration,
        enabled=True,
        volume=0.45,
        loop=True,
        fade_in_s=0.3,
        fade_out_s=0.4,
    )

    stab = StabilizationSettings()
    stab.apply_preset("hypersmooth")

    layout = GaugeLayout.default_16_9()
    layout.apply_style_preset("pure_white")

    out_mp4 = tmp_path / "stabilized_mixed.mp4"
    settings = ExportSettings(
        output_path=str(out_mp4),
        preset_id="youtube_1080p30",
        encoder_name="libx264",
        overlay_fps=10,
        use_hwaccel=False,
        custom_width=320,
        custom_height=180,
        custom_fps=24,
    )

    exporter = VideoExporter(
        timeline=tl,
        layout=layout,
        color_settings=ColorGradeSettings(),
        export_settings=settings,
        series=None,
        stabilization=stab,
    )
    prog_events = []
    res = exporter.run(progress_cb=prog_events.append)
    assert res.success is True, f"Export failed: {res.error_message}\n{res.stderr_tail}"
    assert out_mp4.is_file() and out_mp4.stat().st_size > 1000
    assert any("Pass 2/2" in p.status_text or p.fraction == 1.0 for p in prog_events)

    out_info = probe_video(out_mp4)
    assert out_info.width == 320 and out_info.height == 180
    assert out_info.has_audio is True


def test_cycling_preset_and_trf_shakiness_analysis(tmp_path: Path):
    from app.stabilizer import analyze_trf_shakiness

    stab = StabilizationSettings()
    stab.apply_preset("cycling_road")
    assert stab.enabled is True
    assert stab.shakiness == 7
    assert stab.smoothing == 30
    assert stab.zoom == 5

    trf = tmp_path / "cycling.trf"
    cmd1 = build_vidstab_detect_command("ride.mp4", 0.0, 10.0, trf, stab, ffmpeg_bin="ffmpeg")
    vf1 = cmd1[cmd1.index("-vf") + 1]
    assert "shakiness=7" in vf1 and "mincontrast=0.25" in vf1 and "stepsize=6" in vf1

    flt2 = build_stabilize_video_filter(stab, trf_path=trf)
    assert "smoothing=30" in flt2 and "optalgo=gauss" in flt2 and "zoom=5" in flt2

    # Calm road synthetic .trf (steady smooth forward pan, near-zero jitter)
    calm_trf = tmp_path / "calm.trf"
    calm_lines = ["VID.STAB 1"] + [
        f"Frame {i} (List 3 [(LM 1 0 100 100 32 0.5 0.1),(LM 1 0 200 100 32 0.5 0.1),(LM 1 0 300 100 32 0.5 0.1)])"
        for i in range(1, 20)
    ]
    calm_trf.write_text("\n".join(calm_lines), encoding="utf-8")
    calm_rep = analyze_trf_shakiness(calm_trf, reference_width=1920)
    assert calm_rep.recommended_preset == "gentle"
    assert calm_rep.mean_jitter_px < 1.8

    # Rough gravel / MTB synthetic .trf (heavy alternating +/-15px vibration)
    shaky_trf = tmp_path / "shaky.trf"
    shaky_lines = ["VID.STAB 1"] + [
        f"Frame {i} (List 3 [(LM {15 if i % 2 == 0 else -15} {10 if i % 2 == 0 else -10} 100 100 32 0.5 0.1)])"
        for i in range(1, 20)
    ]
    shaky_trf.write_text("\n".join(shaky_lines), encoding="utf-8")
    shaky_rep = analyze_trf_shakiness(shaky_trf, reference_width=1920)
    assert shaky_rep.recommended_preset == "boost"
    assert shaky_rep.recommended_shakiness == 10
    assert shaky_rep.mean_jitter_px > 9.0


@pytest.mark.skipif(not has_ffmpeg(), reason="FFmpeg required for stabilized preview playback test")
def test_stabilized_edit_preview_playback_order_and_live_stream(qapp, tmp_path: Path):
    from app.stabilizer import detect_clip_shakiness
    from app.ui.workers import PreviewStreamThread, build_preview_stream_command

    ffmpeg = get_ffmpeg_path()
    clip_path = tmp_path / "GX010099.MP4"
    r = subprocess.run(
        [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30:duration=1.5",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            str(clip_path),
        ],
        capture_output=True, text=True, check=False,
    )
    assert r.returncode == 0, r.stderr

    tl = Timeline()
    tl.add_clip(probe_video(clip_path))
    stab = StabilizationSettings()
    stab.apply_preset("cycling_road")

    # Verify every enabled stabilization preset builds a valid preview filter (rx/ry multiple of 16, scale before deshake)
    from app.stabilizer import STABILIZATION_PRESETS
    import re as _re

    for pid in STABILIZATION_PRESETS:
        if pid == "off":
            continue
        p_stab = StabilizationSettings()
        p_stab.apply_preset(pid)
        cmd, w, h, _ = build_preview_stream_command(tl, 0.0, 640, 360, 24, stabilization=p_stab)
        fc = cmd[cmd.index("-filter_complex") + 1]
        assert fc.index("scale=640:360") < fc.index("deshake=")
        assert fc.index("format=yuv420p") < fc.index("deshake=")
        assert fc.index("fps=24") < fc.index("deshake=")
        m = _re.search(r"deshake=rx=(\d+):ry=(\d+)", fc)
        assert m is not None
        assert int(m.group(1)) % 16 == 0 and int(m.group(2)) % 16 == 0

    # Verify PreviewStreamThread streams frames smoothly when stabilization is enabled (without fallback)
    frames = []
    errors = []
    stream = PreviewStreamThread(
        timeline=tl,
        start_time_s=0.0,
        preview_w=640,
        preview_h=360,
        color_settings=ColorGradeSettings(),
        fps=24,
        stabilization=stab,
    )
    stream.frame_ready.connect(lambda t, raw, graded: frames.append((t, raw.width(), raw.height())))
    stream.playback_error.connect(errors.append)
    stream.start()
    assert stream.wait(10000), "Stabilized preview stream timed out!"
    qapp.processEvents()
    assert errors == [], f"Preview playback failed: {errors}"
    assert len(frames) >= 10
    assert frames[0][1] == 640 and frames[0][2] == 360

    # Verify fast Auto-Detect Shake runs cleanly on real video
    rep = detect_clip_shakiness(clip_path, sample_start_s=0.0, sample_duration_s=1.2, use_hwaccel=False, cache_dir=tmp_path)
    assert rep.frames_analyzed >= 10
    assert rep.recommended_preset in ("gentle", "cycling_road", "hypersmooth", "boost")


def test_gyroflow_cli_presets_command_progress_and_export_preview_cache(qapp, tmp_path: Path):
    import json
    from app.paths import get_default_gopro_hero_2024_lens_profile
    from app.stabilizer import (
        build_gyroflow_command,
        build_gyroflow_preset_dict,
        get_gyroflow_cache_path,
        parse_gyroflow_progress_line,
    )
    from app.ui.workers import build_preview_stream_command

    # Bundled GoPro HERO (2024) Wide 16:9 lens profile exists and is valid JSON
    hero_lens = get_default_gopro_hero_2024_lens_profile()
    assert hero_lens is not None and hero_lens.is_file()
    lens_data = json.loads(hero_lens.read_text(encoding="utf-8"))
    assert lens_data["camera_brand"] == "GoPro"
    assert lens_data["lens_model"] == "Wide"
    assert lens_data["calib_dimension"] == {"w": 3840, "h": 2160}

    # Mounted/Bike default: 0.25s smoothness, FOV 1.0, Dynamic zoom 6.0s, 120% cap, Horizon Lock On
    stab = StabilizationSettings()
    stab.apply_preset("gyroflow_cycling")
    assert stab.enabled is True
    assert stab.engine == "gyroflow"
    assert stab.gyroflow_smoothness == pytest.approx(0.25)
    assert stab.gyroflow_fov == pytest.approx(1.0)
    assert stab.gyroflow_zoom_speed == pytest.approx(6.0)
    assert stab.gyroflow_max_zoom == 120
    assert stab.gyroflow_horizon_lock == "full"
    assert stab.gyroflow_lens_profile_mode == "gopro_hero_2024_wide"
    assert stab.gyroflow_4k_downscale_1440p == "auto"
    assert stab.gyroflow_optical_fallback is True

    preset_dict = build_gyroflow_preset_dict(stab)
    assert preset_dict["version"] == 4
    s = preset_dict["stabilization"]
    assert s["fov"] == pytest.approx(1.0)
    assert s["method"] == "Default"
    assert s["smoothing_params"][0]["name"] == "smoothness"
    assert s["smoothing_params"][0]["value"] == pytest.approx(0.25)
    assert s["adaptive_zoom_window"] == pytest.approx(6.0)
    assert s["adaptive_zoom_method"] == 1
    assert s["max_zoom"] == pytest.approx(120.0)
    assert s["horizon_lock_amount"] == 100.0
    assert s["automatic_lock"] is False

    # Trail / Action default: 0.15s smoothness, Horizon Lock Off (for banked leans & action angles)
    stab.apply_preset("gyroflow_trail")
    s_trail = build_gyroflow_preset_dict(stab)["stabilization"]
    assert s_trail["smoothing_params"][0]["value"] == pytest.approx(0.15)
    assert s_trail["horizon_lock_amount"] == 0.0
    assert s_trail["automatic_lock"] is False

    # Banked Auto default: 0.20s smoothness, automatic banked-turn leveling
    stab.apply_preset("gyroflow_horizon")
    s_banked = build_gyroflow_preset_dict(stab)["stabilization"]
    assert s_banked["smoothing_params"][0]["value"] == pytest.approx(0.20)
    assert s_banked["horizon_lock_amount"] == 100.0
    assert s_banked["automatic_lock"] is True

    # Static crop uses adaptive_zoom_window = -1.0; No zoom uses 0.0
    stab.gyroflow_zoom_mode = "static"
    assert build_gyroflow_preset_dict(stab)["stabilization"]["adaptive_zoom_window"] == -1.0
    stab.gyroflow_zoom_mode = "none"
    assert build_gyroflow_preset_dict(stab)["stabilization"]["adaptive_zoom_window"] == 0.0
    stab.apply_preset("gyroflow_cycling")

    # Command line flags: GoPro Wide lens profile passed, ~50 Mbps H.265 source-matched bitrate, audio copy
    src = tmp_path / "GX010001.MP4"
    src.write_bytes(b"0" * 1024)
    out = tmp_path / "gf_out.mp4"

    cmd_gpu = build_gyroflow_command(
        src, out, stab, source_bitrate_kbps=50000, source_width=3840, source_height=2160,
        use_gpu=True, gyroflow_bin="Gyroflow.exe",
    )
    assert cmd_gpu[0] == "Gyroflow.exe"
    assert str(hero_lens.resolve()) in cmd_gpu
    assert "-f" in cmd_gpu and "--stdout-progress" in cmd_gpu
    assert "--optical-correction" in cmd_gpu and "50" in cmd_gpu
    assert "--no-gpu-decoding" not in cmd_gpu
    out_p = json.loads(cmd_gpu[cmd_gpu.index("-p") + 1])
    assert out_p["codec"] == "H.265/HEVC"
    assert out_p["bitrate"] == pytest.approx(50.0)
    assert out_p["audio_codec"] == "Copy"
    assert out_p["use_gpu"] is True
    # At 120% max zoom, 4K stays native 4K
    assert "output_width" not in out_p

    # Pushing dynamic zoom limit past 120% on a 4K clip auto-exports at 2560x1440 to avoid upscaling cropped pixels
    stab.gyroflow_max_zoom = 135
    cmd_1440 = build_gyroflow_command(
        src, out, stab, source_bitrate_kbps=0, source_width=3840, source_height=2160,
        use_gpu=True, gyroflow_bin="Gyroflow.exe",
    )
    out_1440 = json.loads(cmd_1440[cmd_1440.index("-p") + 1])
    assert out_1440["bitrate"] == pytest.approx(50.0)
    assert out_1440["output_width"] == 2560 and out_1440["output_height"] == 1440

    # Auto lens profile mode omits explicit lens JSON positional arg
    stab.gyroflow_lens_profile_mode = "auto"
    cmd_cpu = build_gyroflow_command(src, out, stab, source_width=1920, source_height=1080, use_gpu=False, gyroflow_bin="Gyroflow.exe")
    assert str(hero_lens.resolve()) not in cmd_cpu
    assert "--no-gpu-decoding" in cmd_cpu
    out_cpu = json.loads(cmd_cpu[cmd_cpu.index("-p") + 1])
    assert out_cpu["use_gpu"] is False
    assert "output_width" not in out_cpu  # 1080p clip is never downscaled to 1440p
    stab.apply_preset("gyroflow_cycling")

    # Progress line parsing
    sync_p = parse_gyroflow_progress_line("[00000001] Synchronization progress: 50.0%")
    assert sync_p is not None and 0.05 <= sync_p[0] <= 0.10
    ren_p = parse_gyroflow_progress_line("[00000001] Rendering progress: 900/1800 frames (50.0%) ETA 12.5s")
    assert ren_p is not None and 0.50 <= ren_p[0] <= 0.65 and "12.5s" in ren_p[1]
    done_p = parse_gyroflow_progress_line("[00000001] Rendering completed: out.mp4")
    assert done_p is not None and done_p[0] == 1.0

    # When a cached Gyroflow clip exists, export and preview substitute it & skip vidstab/deshake
    cached_gf = get_gyroflow_cache_path(src, stab)
    cached_gf.write_bytes(b"1" * 32_768)
    try:
        tl = Timeline()
        tl.add_clip(MediaInfo(str(src), 1920, 1080, 30.0, 10.0, True, "hevc", "aac"))

        exp_cmd, _, _, _ = build_ffmpeg_command(
            tl,
            ColorGradeSettings(),
            ExportSettings(output_path=str(tmp_path / "final.mp4"), encoder_name="libx264"),
            has_overlay=False,
            ffmpeg_bin="ffmpeg",
            stabilization=stab,
            gyroflow_clip_map={0: cached_gf},
        )
        assert str(cached_gf) in exp_cmd
        exp_fc = exp_cmd[exp_cmd.index("-filter_complex") + 1]
        assert "vidstabtransform" not in exp_fc and "deshake" not in exp_fc

        prev_cmd, _, _, _ = build_preview_stream_command(tl, 0.0, 640, 360, 24, stabilization=stab)
        assert str(cached_gf) in prev_cmd
        prev_fc = prev_cmd[prev_cmd.index("-filter_complex") + 1]
        assert "deshake=" not in prev_fc
    finally:
        cached_gf.unlink(missing_ok=True)

    # Project round-trip & UI switching to Gyroflow controls
    proj = StudioProject()
    proj.stabilization.apply_preset("gyroflow_cycling")
    saved = proj.save(tmp_path / "v14.tstudio")
    loaded = StudioProject.load(saved)
    assert loaded.stabilization.engine == "gyroflow"
    assert loaded.stabilization.gyroflow_smoothness == pytest.approx(0.25)
    assert loaded.stabilization.gyroflow_zoom_speed == pytest.approx(6.0)
    assert loaded.stabilization.gyroflow_max_zoom == 120
    assert loaded.stabilization.gyroflow_horizon_lock == "full"
    assert loaded.stabilization.gyroflow_lens_profile_mode == "gopro_hero_2024_wide"
    assert loaded.stabilization.gyroflow_4k_downscale_1440p == "auto"

    win = MainWindow()
    win.inspector._on_stab_preset_clicked("gyroflow_cycling")
    assert win.project.stabilization.engine == "gyroflow"
    assert not win.inspector._gyroflow_controls.isHidden()
    assert win.inspector._vidstab_controls.isHidden()
    assert win.inspector._lbl_gf_smooth.text() == "0.25s"
    assert win.inspector._lbl_gf_zoom_speed.text() == "6.0s"
    assert win.inspector._lbl_gf_max_zoom.text() == "120%"
    assert "Gyroflow" in win.inspector._btn_stab_analyze.text()
    win.close()


def test_binary_trf_shakiness_parsing(tmp_path: Path):
    """Verify analyze_trf_shakiness handles libvidstab binary TRF1 files (Windows FFmpeg default)."""
    import struct
    from app.stabilizer import analyze_trf_shakiness

    def _write_binary_trf(path: Path, frame_dx_dy: list[tuple[int, int]]) -> None:
        buf = bytearray(b"TRF1")
        buf += struct.pack("<iiid", 15, 7, 6, 0.25)
        # Frame 1 typically has 0 localmotions
        buf += struct.pack("<ii", 1, 0)
        for idx, (dx, dy) in enumerate(frame_dx_dy, start=2):
            buf += struct.pack("<ii", idx, 2)
            buf += struct.pack("<hhhhhdd", dx, dy, 100, 100, 16, 0.5, 1.0)
            buf += struct.pack("<hhhhhdd", dx, dy, 200, 200, 16, 0.5, 1.0)
        path.write_bytes(bytes(buf))

    calm_trf = tmp_path / "calm_bin.trf"
    _write_binary_trf(calm_trf, [(0, 0) for _ in range(25)])
    calm_rep = analyze_trf_shakiness(calm_trf, reference_width=640)
    assert calm_rep.frames_analyzed == 25
    assert calm_rep.recommended_preset == "gentle"
    assert calm_rep.mean_jitter_px == 0.0

    shaky_trf = tmp_path / "shaky_bin.trf"
    _write_binary_trf(shaky_trf, [(14 if i % 2 == 0 else -14, 10 if i % 2 == 0 else -10) for i in range(25)])
    shaky_rep = analyze_trf_shakiness(shaky_trf, reference_width=640)
    assert shaky_rep.frames_analyzed == 25
    assert shaky_rep.recommended_preset == "boost"
    assert shaky_rep.recommended_shakiness == 10
    assert shaky_rep.mean_jitter_px > 20.0


def test_alpine_descent_crit_enduro_templates_and_cadencecut_branding(qapp):
    """Verify Alpine Descent, Crit Broadcast, Enduro HUD templates render cleanly and CadenceCut branding is active."""
    from app import APP_NAME, PROJECT_EXT
    from app.gauge_layout import ALPINE_DESCENT_GAUGES, OVERLAY_THEMES

    assert APP_NAME == "CadenceCut"
    assert PROJECT_EXT == ".ccut"
    for tid in ("alpine_descent", "crit_broadcast", "enduro_hud"):
        assert tid in OVERLAY_THEMES

    series = TelemetrySeries(
        [
            TelemetryPoint(
                elapsed_s=0.0, timestamp=1_700_000_000.0, speed_mps=12.0, power_w=220.0,
                heart_rate_bpm=145.0, cadence_rpm=88.0, altitude_m=2250.0, grade_pct=-5.0,
                distance_m=0.0, lat=46.570, lon=8.350,
            ),
            TelemetryPoint(
                elapsed_s=42.0, timestamp=1_700_000_042.0, speed_mps=14.3, power_w=0.0,
                heart_rate_bpm=158.0, cadence_rpm=86.0, altitude_m=2025.0, grade_pct=-6.0,
                distance_m=12_400.0, lat=46.559, lon=8.368,
            ),
            TelemetryPoint(
                elapsed_s=90.0, timestamp=1_700_000_090.0, speed_mps=16.0, power_w=180.0,
                heart_rate_bpm=152.0, cadence_rpm=90.0, altitude_m=1800.0, grade_pct=-7.0,
                distance_m=24_000.0, lat=46.545, lon=8.390,
            ),
        ]
    )
    sample = series.sample_at(42.0, smoothing="instant")

    for aspect, (w, h) in (("16:9", (640, 360)), ("9:16", (360, 640))):
        layout = GaugeLayout.default_9_16() if aspect == "9:16" else GaugeLayout.default_16_9()
        for tid in ("alpine_descent", "crit_broadcast", "enduro_hud"):
            layout.apply_style_preset(tid, update_visibility=True)
            if tid == "alpine_descent":
                vis = {g.kind for g in layout.visible_gauges()}
                assert vis == ALPINE_DESCENT_GAUGES
                assert layout.gauges["route_map"].x < 0.05
                assert layout.gauges["elevation_profile"].x == 0.0
            renderer = OverlayRenderer(layout=layout, series=series)
            raw = renderer.render_frame_bytes(sample, w, h)
            assert len(raw) == w * h * 4
            assert any(b != 0 for b in raw[3::4])  # non-empty rendered alpha pixels

    # Verify UI applies Alpine Descent template and Alpine Cinema 3D LUT cleanly
    win = MainWindow()
    win.inspector._on_theme_clicked("alpine_descent")
    assert win.project.active_layout.theme == "alpine_descent"
    win.inspector._on_preset_clicked("alpine_cinema")
    assert win.project.color_settings.preset == "alpine_cinema"
    assert win.inspector._edit_lut.text().endswith("alpine_cinema.cube")
    win.close()


