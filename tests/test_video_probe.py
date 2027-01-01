"""Unit tests for app/video_probe.py: GoPro chapter grouping, ffprobe parsing, and HW encoder probing."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.video_probe import (
    build_encoder_args,
    group_gopro_chapters,
    parse_encoders_output,
    parse_ffprobe_json,
)


def test_gopro_chapter_grouping_modern_and_legacy_out_of_order():
    paths = [
        Path("/clips/GX030123.MP4"),
        Path("/clips/intro.mp4"),
        Path("/clips/GX010123.MP4"),
        Path("/clips/GH020456.MP4"),
        Path("/clips/GX020123.MP4"),
        Path("/clips/GH010456.MP4"),
        Path("/clips/GP010999.MP4"),
        Path("/clips/GOPR0999.MP4"),
    ]
    groups = group_gopro_chapters(paths)
    assert len(groups) == 4

    # GX 0123 ordered 01 -> 02 -> 03
    assert groups[0].is_chapter_group is True
    assert [p.name for p in groups[0].files] == ["GX010123.MP4", "GX020123.MP4", "GX030123.MP4"]

    # Standalone non-GoPro clip preserved
    assert groups[1].is_chapter_group is False
    assert [p.name for p in groups[1].files] == ["intro.mp4"]

    # GH 0456 ordered 01 -> 02
    assert groups[2].is_chapter_group is True
    assert [p.name for p in groups[2].files] == ["GH010456.MP4", "GH020456.MP4"]

    # Legacy GOPR0999 + GP010999 ordered chapter 0 -> 1
    assert groups[3].is_chapter_group is True
    assert [p.name for p in groups[3].files] == ["GOPR0999.MP4", "GP010999.MP4"]


def test_gopro_chapters_in_different_folders_do_not_collide():
    paths = [
        Path("/ride_a/GX010001.MP4"),
        Path("/ride_b/GX010001.MP4"),
    ]
    groups = group_gopro_chapters(paths)
    assert len(groups) == 2
    assert groups[0].files == [Path("/ride_a/GX010001.MP4")]
    assert groups[1].files == [Path("/ride_b/GX010001.MP4")]


def test_parse_ffprobe_json_extracts_metadata_and_rotation():
    payload = {
        "streams": [
            {
                "codec_type": "video",
                "codec_name": "hevc",
                "width": 3840,
                "height": 2160,
                "avg_frame_rate": "60000/1001",
                "side_data_list": [{"rotation": -90}],
            },
            {
                "codec_type": "audio",
                "codec_name": "aac",
            },
        ],
        "format": {
            "duration": "123.45",
            "size": "50000000",
            "tags": {"creation_time": "2026-07-04T08:15:30.000000Z"},
        },
    }
    info = parse_ffprobe_json(payload, "/clips/GX010001.MP4")
    # -90 rotation swaps width & height
    assert info.width == 2160
    assert info.height == 3840
    assert info.fps == pytest.approx(59.9400599, rel=1e-4)
    assert info.duration == pytest.approx(123.45)
    assert info.has_audio is True
    assert info.video_codec == "hevc"
    assert info.audio_codec == "aac"
    assert info.creation_time == datetime(2026, 7, 4, 8, 15, 30, tzinfo=timezone.utc)


def test_dynamic_encoder_parsing_and_vendor_specific_flags():
    sample_stdout = """
 Encoders:
 V..... = Video
 ------
 V..... libx264              libx264 H.264 / AVC / MPEG-4 AVC / MPEG-4 part 10
 V....D h264_nvenc           NVIDIA NVENC H.264 encoder
 V..... h264_qsv             H.264 / AVC / MPEG-4 AVC / MPEG-4 part 10 (Intel Quick Sync Video acceleration)
 V..... h264_amf             AMD AMF H.264 Encoder
 V..... h264_videotoolbox    VideoToolbox H.264 Encoder
 A..... aac                  AAC (Advanced Audio Coding)
"""
    detected = parse_encoders_output(sample_stdout)
    names = [e.name for e in detected]
    assert names == ["h264_nvenc", "h264_qsv", "h264_amf", "h264_videotoolbox", "libx264"]

    nv = build_encoder_args("h264_nvenc", 16000)
    assert "-cq" in nv and "p4" in nv and "nv12" in nv
    assert "p3" in build_encoder_args("h264_nvenc", 16000, quality_mode="compact")
    assert "p5" in build_encoder_args("h264_nvenc", 16000, quality_mode="high")

    qsv = build_encoder_args("h264_qsv", 16000)
    assert "-global_quality" in qsv
    assert "-cq" not in qsv and "p4" not in qsv and "p5" not in qsv

    amf = build_encoder_args("h264_amf", 16000)
    assert "-quality" in amf and "vbr_peak" in amf
    assert "-cq" not in amf and "p4" not in amf and "p5" not in amf

    vt = build_encoder_args("h264_videotoolbox", 16000)
    assert "-allow_sw" in vt
    assert "-cq" not in vt

    cpu = build_encoder_args("libx264", 16000)
    assert "-crf" in cpu and "libx264" in cpu
    assert "-cq" not in cpu
