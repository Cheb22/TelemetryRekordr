"""Unit tests for gauge_layout.py and overlay_renderer.py: JSON presets, zones, privacy masking, and RGBA rendering."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QColor, QImage

from app.fit_parser import TelemetryPoint, TelemetrySeries
from app.gauge_layout import GaugeLayout
from app.overlay_renderer import (
    OverlayRenderer,
    apply_privacy_mask,
    get_hr_zone,
    get_power_zone,
    is_in_privacy_zone,
)


def test_gauge_layout_16_9_and_9_16_json_roundtrip(tmp_path: Path):
    l16 = GaugeLayout.default_16_9()
    l16.ftp_watts = 310
    l16.max_hr = 195
    l16.privacy_radius_m = 500.0
    l16.units = "imperial"
    l16.gauges["power"].x = 0.25
    l16.gauges["power"].scale = 1.4

    out16 = l16.save_json(tmp_path / "layout_16_9.json")
    loaded16 = GaugeLayout.load_json(out16)
    assert loaded16.aspect_ratio == "16:9"
    assert loaded16.ftp_watts == 310
    assert loaded16.max_hr == 195
    assert loaded16.privacy_radius_m == 500.0
    assert loaded16.units == "imperial"
    assert loaded16.gauges["power"].x == 0.25
    assert loaded16.gauges["power"].scale == 1.4

    l9 = GaugeLayout.default_9_16()
    out9 = l9.save_json(tmp_path / "layout_9_16.json")
    loaded9 = GaugeLayout.load_json(out9)
    assert loaded9.aspect_ratio == "9:16"
    assert "route_map" in loaded9.gauges


def test_dynamic_power_and_hr_zone_colors():
    # FTP = 250W
    assert get_power_zone(100, 250)[0] == 1  # <55%
    assert get_power_zone(160, 250)[0] == 2  # 64%
    assert get_power_zone(210, 250)[0] == 3  # 84%
    assert get_power_zone(250, 250)[0] == 4  # 100%
    assert get_power_zone(285, 250)[0] == 5  # 114%
    assert get_power_zone(340, 250)[0] == 6  # 136%
    assert get_power_zone(450, 250)[0] == 7  # 180%
    assert get_power_zone(None, 250)[0] == 0

    # Max HR = 200
    assert get_hr_zone(110, 200)[0] == 1
    assert get_hr_zone(130, 200)[0] == 2
    assert get_hr_zone(150, 200)[0] == 3
    assert get_hr_zone(170, 200)[0] == 4
    assert get_hr_zone(190, 200)[0] == 5


def test_privacy_zone_route_masking():
    # ~111 meters per 0.001 deg latitude; track spans ~2.2 km north
    track = [(51.5000 + i * 0.001, -0.1000) for i in range(21)]

    # 300m privacy radius should mask points near start (0..2) and end (18..20), keeping middle visible
    masked = apply_privacy_mask(track, radius_m=300.0)
    assert len(masked) == len(track)
    assert masked[0] is None
    assert masked[1] is None
    assert masked[2] is None
    assert masked[10] == track[10]
    assert masked[-1] is None
    assert masked[-2] is None

    assert is_in_privacy_zone(track[0][0], track[0][1], track, 300.0) is True
    assert is_in_privacy_zone(track[-1][0], track[-1][1], track, 300.0) is True
    assert is_in_privacy_zone(track[10][0], track[10][1], track, 300.0) is False

    # Radius 0 disables masking completely
    unmasked = apply_privacy_mask(track, radius_m=0.0)
    assert all(pt is not None for pt in unmasked)


def test_qpainter_overlay_renderer_rgba_bytes_and_logo(qapp, tmp_path: Path):
    base_ts = 1_700_000_000.0
    pts = [
        TelemetryPoint(
            elapsed_s=float(i),
            timestamp=base_ts + i,
            lat=51.500 + i * 0.0005,
            lon=-0.100 + i * 0.0004,
            speed_mps=9.5,
            power_w=295.0,
            cadence_rpm=92.0,
            heart_rate_bpm=168.0,
            altitude_m=120.0 + i * 3.0,
            grade_pct=6.5,
            distance_m=i * 100.0,
        )
        for i in range(20)
    ]
    series = TelemetrySeries(pts)

    # Create tiny custom PNG logo
    logo_path = tmp_path / "logo.png"
    logo = QImage(40, 40, QImage.Format_RGBA8888)
    logo.fill(QColor(0, 180, 216, 255))
    logo.save(str(logo_path))

    layout = GaugeLayout.default_16_9()
    layout.privacy_radius_m = 200.0
    layout.gauges["custom_logo"].custom_image_path = str(logo_path)
    layout.gauges["custom_logo"].visible = True

    renderer = OverlayRenderer(layout=layout, series=series)
    sample = series.sample_at(10.0, smoothing="3s")
    raw = renderer.render_frame_bytes(sample, 640, 360)

    assert len(raw) == 640 * 360 * 4
    # Must contain both transparent background pixels (alpha=0) and opaque gauge pixels (alpha>0)
    alphas = raw[3::4]
    assert 0 in alphas
    assert max(alphas) > 150
