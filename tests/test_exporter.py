"""Unit and live FFmpeg integration tests for app/exporter.py."""

from __future__ import annotations

import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.color_grader import ColorGradeSettings
from app.exporter import (
    ExportSettings,
    VideoExporter,
    build_atempo_chain,
    build_ffmpeg_command,
)
from app.fit_parser import TelemetryPoint, TelemetrySeries
from app.gauge_layout import GaugeLayout
from app.paths import get_ffmpeg_path, has_ffmpeg
from app.timeline import Timeline
from app.video_probe import MediaInfo, probe_video


def _media(path: str, dur: float, dt: datetime, has_audio: bool = True) -> MediaInfo:
    return MediaInfo(
        path=path,
        width=1920,
        height=1080,
        fps=60.0,
        duration=dur,
        has_audio=has_audio,
        video_codec="h264",
        audio_codec="aac" if has_audio else None,
        creation_time=dt,
    )


def test_atempo_chain_decomposition():
    assert build_atempo_chain(1.0) == ""
    assert build_atempo_chain(0.5) == "atempo=0.5000"
    assert build_atempo_chain(2.0) == "atempo=2.0000"
    assert build_atempo_chain(4.0) == "atempo=2.0000,atempo=2.0000"
    assert build_atempo_chain(8.0) == "atempo=2.0000,atempo=2.0000,atempo=2.0000"
    assert build_atempo_chain(3.0) == "atempo=2.0000,atempo=1.5000"


def test_ffmpeg_command_generation_multi_clip_pip_grading_wind_and_encoders():
    t0 = datetime(2026, 7, 1, 9, 0, 0, tzinfo=timezone.utc)
    tl = Timeline()
    tl.add_clip(_media("a.mp4", 10.0, t0, has_audio=True))
    tl.add_clip(_media("b.mp4", 12.0, t0 + timedelta(seconds=10), has_audio=False), transition_in="dissolve", transition_duration=1.0)
    tl.set_clip_speed(0, 4.0)
    pip = tl.auto_align_pip(_media("rear.mp4", 15.0, t0 + timedelta(seconds=1)))
    pip.horizontal_flip = True

    color = ColorGradeSettings(wind_noise_reduction=True)
    color.apply_preset("gopro_vibrant")

    # 1. NVIDIA 16:9 4K60
    exp_nv = ExportSettings(
        output_path="out.mp4",
        preset_id="youtube_4k60",
        encoder_name="h264_nvenc",
        overlay_fps=15,
    )
    cmd, w, h, dur = build_ffmpeg_command(tl, color, exp_nv, has_overlay=True, ffmpeg_bin="ffmpeg")
    assert (w, h) == (3840, 2160)
    assert "-hwaccel" in cmd and "auto" in cmd
    assert "pipe:0" in cmd
    assert "-c:v" in cmd and "h264_nvenc" in cmd
    fc = cmd[cmd.index("-filter_complex") + 1]
    assert "atempo=2.0000,atempo=2.0000" in fc
    assert "anullsrc=" in fc  # silent clip B padded for acrossfade
    assert "xfade=transition=dissolve" in fc
    assert "acrossfade=" in fc
    assert "hflip" in fc  # rear PiP flipped
    assert "highpass=f=120,afftdn" in fc
    assert "overlay=x=0:y=0:shortest=1" in fc

    # 2. Vertical 9:16 with AMD AMF (no NVENC flags!)
    exp_amf = ExportSettings(
        output_path="shorts.mp4",
        preset_id="vertical_1080x1920_60",
        encoder_name="h264_amf",
        overlay_fps=30,
    )
    cmd_amf, w2, h2, _ = build_ffmpeg_command(tl, color, exp_amf, has_overlay=True, ffmpeg_bin="ffmpeg")
    assert (w2, h2) == (1080, 1920)
    assert "h264_amf" in cmd_amf
    assert "-cq" not in cmd_amf and "p5" not in cmd_amf

    # 3. Transparent Overlay-Only (WebM VP9 Alpha & ProRes 4444)
    exp_vp9 = ExportSettings(output_path="overlay.webm", preset_id="overlay_webm_vp9", overlay_fps=10)
    cmd_vp9, _, _, _ = build_ffmpeg_command(tl, color, exp_vp9, layout=GaugeLayout.default_9_16(), ffmpeg_bin="ffmpeg")
    assert "libvpx-vp9" in cmd_vp9 and "yuva420p" in cmd_vp9 and "1080x1920" in cmd_vp9

    exp_prores = ExportSettings(output_path="overlay.mov", preset_id="overlay_prores_4444", overlay_fps=15)
    cmd_pr, _, _, _ = build_ffmpeg_command(tl, color, exp_prores, layout=GaugeLayout.default_16_9(), ffmpeg_bin="ffmpeg")
    assert "prores_ks" in cmd_pr and "yuva444p10le" in cmd_pr


@pytest.mark.skipif(not has_ffmpeg(), reason="FFmpeg binary required for live export smoke test")
def test_live_streaming_pipe_export_and_hw_fallback(qapp, tmp_path: Path):
    ffmpeg = get_ffmpeg_path()
    # Generate a tiny 1.5s synthetic test MP4 with audio
    src_mp4 = tmp_path / "test_src.mp4"
    gen = subprocess.run(
        [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x180:rate=30:duration=1.5",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=1.5",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(src_mp4),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert gen.returncode == 0, gen.stderr

    info = probe_video(src_mp4)
    tl = Timeline()
    tl.add_clip(info)

    base_ts = info.creation_timestamp or 1_700_000_000.0
    series = TelemetrySeries(
        [
            TelemetryPoint(
                elapsed_s=float(i),
                timestamp=base_ts + i,
                lat=51.5 + i * 0.0005,
                lon=-0.1 + i * 0.0005,
                speed_mps=10.0 + i,
                power_w=260.0 + i * 20.0,
                cadence_rpm=90.0,
                heart_rate_bpm=155.0,
                altitude_m=100.0 + i * 2.0,
                grade_pct=4.0,
                distance_m=i * 10.0,
            )
            for i in range(4)
        ]
    )

    layout = GaugeLayout.default_16_9()
    color = ColorGradeSettings(wind_noise_reduction=True)
    color.apply_preset("gopro_vibrant")

    # Request a non-working GPU encoder (h264_nvenc on headless CPU box) -> must auto-fallback to libx264!
    out_mp4 = tmp_path / "exported_with_overlay.mp4"
    settings = ExportSettings(
        output_path=str(out_mp4),
        preset_id="youtube_1080p30",
        encoder_name="h264_nvenc",
        overlay_fps=10,
        use_hwaccel=True,
        auto_fallback_to_cpu=True,
        custom_width=320,
        custom_height=180,
        custom_fps=30,
    )

    exporter = VideoExporter(
        timeline=tl,
        layout=layout,
        color_settings=color,
        export_settings=settings,
        series=series,
    )
    res = exporter.run()
    assert res.success is True, f"Export failed: {res.error_message}\n{res.stderr_tail}"
    assert out_mp4.is_file() and out_mp4.stat().st_size > 1000
    # Verify NO temporary PNG frame sequences were written to tmp_path
    assert list(tmp_path.glob("*.png")) == []

    # Probe exported video
    out_info = probe_video(out_mp4)
    assert out_info.width == 320
    assert out_info.height == 180
    assert out_info.has_audio is True

    # Also test transparent overlay-only WebM VP9 alpha export
    out_webm = tmp_path / "overlay_alpha.webm"
    ov_settings = ExportSettings(
        output_path=str(out_webm),
        preset_id="overlay_webm_vp9",
        overlay_fps=10,
        custom_width=320,
        custom_height=180,
    )
    ov_exporter = VideoExporter(
        timeline=tl,
        layout=layout,
        color_settings=ColorGradeSettings(),
        export_settings=ov_settings,
        series=series,
    )
    ov_res = ov_exporter.run()
    assert ov_res.success is True, f"Overlay export failed: {ov_res.error_message}\n{ov_res.stderr_tail}"
    assert out_webm.is_file() and out_webm.stat().st_size > 500
