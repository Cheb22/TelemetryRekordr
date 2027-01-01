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
    assert "lutyuv=" in vf
    assert "colorbalance=" not in vf


def test_windows_path_escaping_for_lut3d():
    escaped = escape_ffmpeg_filter_path(r"C:\Users\Rider\AppData\Roaming\CadenceCut\my'lut.cube")
    assert escaped == r"C\:/Users/Rider/AppData/Roaming/CadenceCut/my\'lut.cube"

    settings = ColorGradeSettings(lut_path=r"C:\luts\gopro_vibrant.cube")
    vf = build_video_filter(settings)
    assert vf.startswith(r"lut3d=file='C\:/luts/gopro_vibrant.cube':interp=tetrahedral")


def test_bundled_cube_luts_parse_and_grade_preview_array():
    luts_dir = get_luts_dir()
    cube_files = sorted(luts_dir.glob("*.cube"))
    assert len(cube_files) >= 5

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


def test_alpine_cinema_preset_and_3d_lut():
    """Verify Alpine Cinema attaches bundled alpine_cinema.cube and bakes into a single-pass tetrahedral LUT."""
    settings = ColorGradeSettings()
    settings.apply_preset("alpine_cinema")
    assert settings.preset == "alpine_cinema"
    assert settings.lut_path is not None and settings.lut_path.endswith("alpine_cinema.cube")
    vf = build_video_filter(settings)
    assert "lut3d=" in vf and "alpine_cinema" in vf and "interp=tetrahedral" in vf
    # Sliders should be baked into the single cached LUT pass (no extra eq/colorbalance ping-pong)
    assert "eq=" not in vf and "colorbalance=" not in vf

    # Switching back to neutral clears bundled LUT
    settings.apply_preset("neutral")
    assert settings.lut_path is None

    # Verify lifted cool-slate shadows and olive shift on bright GoPro green grass
    settings.apply_preset("alpine_cinema")
    black = np.zeros((8, 8, 3), dtype=np.uint8)
    graded_black = grade_rgb_array(black, settings)
    assert int(graded_black[0, 0, 2]) > int(graded_black[0, 0, 0])  # cool slate lift in shadows
    assert int(graded_black[0, 0, 1]) >= 4  # gently lifted matte black floor

    neon_grass = np.full((8, 8, 3), [40, 190, 50], dtype=np.uint8)
    graded_grass = grade_rgb_array(neon_grass, settings)
    # Red rises relative to green (shifting neon green toward warm alpine olive)
    assert (graded_grass[0, 0, 0] / max(1, graded_grass[0, 0, 1])) > (40.0 / 190.0)

