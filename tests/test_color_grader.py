"""Unit tests for app/color_grader.py: presets, .cube LUT parsing, FFmpeg filters, and preview grading."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from app.color_grader import (
    ColorGradeSettings,
    CubeLUT3D,
    build_audio_filter,
    build_video_filter,
    escape_ffmpeg_filter_path,
    grade_rgb_array,
)
from app.paths import get_luts_dir


def test_color_preset_and_ffmpeg_filter_compilation():
    settings = ColorGradeSettings()
    assert build_video_filter(settings) == ""
    assert build_audio_filter(False) == ""
    assert build_audio_filter(True) == "highpass=f=120,afftdn"

    settings.apply_preset("golden_hour")
    vf = build_video_filter(settings)
    assert "eq=brightness=" in vf
    assert "contrast=1.120" in vf
    assert "saturation=1.180" in vf
    assert "colorbalance=" in vf


def test_windows_path_escaping_for_lut3d():
    escaped = escape_ffmpeg_filter_path(r"C:\Users\Rider\AppData\Roaming\TelemetryStudio\my'lut.cube")
    assert escaped == r"C\:/Users/Rider/AppData/Roaming/TelemetryStudio/my\'lut.cube"

    settings = ColorGradeSettings(lut_path=r"C:\luts\gopro_vibrant.cube")
    vf = build_video_filter(settings)
    assert vf.startswith(r"lut3d=file='C\:/luts/gopro_vibrant.cube':interp=trilinear")


def test_bundled_cube_luts_parse_and_grade_preview_array():
    luts_dir = get_luts_dir()
    cube_files = sorted(luts_dir.glob("*.cube"))
    assert len(cube_files) >= 4

    cool_lut = luts_dir / "cool_cinematic.cube"
    warm_lut = luts_dir / "golden_hour.cube"
    lut = CubeLUT3D.from_file(cool_lut)
    assert lut.size == 9
    assert lut.table.shape == (9, 9, 9, 3)

    img = np.full((32, 48, 3), 128, dtype=np.uint8)
    cool_graded = grade_rgb_array(img, ColorGradeSettings(lut_path=str(cool_lut)))
    assert cool_graded.shape == img.shape
    assert cool_graded.dtype == np.uint8
    assert int(cool_graded[0, 0, 2]) > int(cool_graded[0, 0, 0])

    warm_settings = ColorGradeSettings(lut_path=str(warm_lut), temperature=0.4, contrast=1.2)
    warm_graded = grade_rgb_array(img, warm_settings)
    assert int(warm_graded[0, 0, 0]) > int(warm_graded[0, 0, 2])
