"""Unit tests for app/fit_parser.py: interpolation, smoothing, highlights, missing fields, and FIT binary decode."""

from __future__ import annotations

import struct
from pathlib import Path

import pytest

from app.fit_parser import TelemetryPoint, TelemetrySeries, parse_fit_file


def _fit_crc(data: bytes) -> int:
    crc_table = (
        0x0000, 0xCC01, 0xD801, 0x1400, 0xF001, 0x3C00, 0x2800, 0xE401,
        0xA001, 0x6C00, 0x7800, 0xB401, 0x5000, 0x9C01, 0x8801, 0x4400,
    )
    crc = 0
    for byte in data:
        tmp = crc_table[crc & 0xF]
        crc = (crc >> 4) & 0x0FFF
        crc = crc ^ tmp ^ crc_table[byte & 0xF]
        tmp = crc_table[crc & 0xF]
        crc = (crc >> 4) & 0x0FFF
        crc = crc ^ tmp ^ crc_table[(byte >> 4) & 0xF]
    return crc


def _build_minimal_fit_file(path: Path) -> Path:
    """Build a valid minimal binary .fit file containing 3 record messages (global msg 20)."""
    # Definition message for local msg 0 -> global msg 20 (record), little endian
    # Fields:
    #   253: timestamp (uint32, 4B, base type 0x86)
    #   7:   power     (uint16, 2B, base type 0x84)
    #   3:   heart_rate(uint8,  1B, base type 0x02)
    #   6:   speed     (uint16, 2B, base type 0x84, scale 1000 -> m/s)
    defn = struct.pack(
        "<BBBH B BBB BBB BBB BBB",
        0x40,  # definition header, local msg 0
        0,     # reserved
        0,     # architecture: little-endian
        20,    # global mesg num: record
        4,     # num fields
        253, 4, 0x86,
        7, 2, 0x84,
        3, 1, 0x02,
        6, 2, 0x84,
    )

    # FIT epoch starts 1989-12-31T00:00:00Z; use 1_000_000_000s after FIT epoch
    base_ts = 1_000_000_000
    recs = b"".join(
        [
            struct.pack("<B I H B H", 0x00, base_ts + 0, 200, 140, 8000),
            struct.pack("<B I H B H", 0x00, base_ts + 1, 300, 145, 9000),
            struct.pack("<B I H B H", 0x00, base_ts + 2, 400, 150, 10000),
        ]
    )
    body = defn + recs
    header_wo_crc = struct.pack("<BBHI4s", 14, 0x20, 2110, len(body), b".FIT")
    header = header_wo_crc + struct.pack("<H", _fit_crc(header_wo_crc))
    full_no_crc = header + body
    full = full_no_crc + struct.pack("<H", _fit_crc(full_no_crc))
    path.write_bytes(full)
    return path


def _make_sample_series() -> TelemetrySeries:
    base_ts = 1_700_000_000.0
    points = []
    # 15 seconds of 1Hz data with known ramp, peak power at t=8, top speed at t=11, steep climb t=4..7
    powers = [100, 120, 140, 200, 250, 300, 350, 400, 650, 300, 250, 220, 200, 180, 150]
    speeds = [5.0, 6.0, 7.0, 8.0, 6.0, 5.5, 5.5, 6.0, 10.0, 12.0, 14.0, 16.5, 13.0, 10.0, 8.0]
    grades = [0.0, 1.0, 2.0, 5.0, 10.0, 12.0, 11.0, 4.0, 1.0, -2.0, -4.0, -5.0, 0.0, 0.0, 0.0]
    dist = 0.0
    alt = 100.0
    for i in range(15):
        if i > 0:
            dist += speeds[i]
            alt += speeds[i] * (grades[i] / 100.0)
        points.append(
            TelemetryPoint(
                elapsed_s=float(i),
                timestamp=base_ts + i,
                lat=51.5000 + i * 0.0001,
                lon=-0.1000 + i * 0.0001,
                speed_mps=speeds[i],
                power_w=float(powers[i]),
                cadence_rpm=85.0 + i,
                heart_rate_bpm=140.0 + i * 2.0,
                altitude_m=alt,
                grade_pct=grades[i],
                distance_m=dist,
            )
        )
    return TelemetrySeries(points)


def test_linear_interpolation_between_1hz_points():
    series = _make_sample_series()
    s = series.sample_at(0.5, smoothing="instant")
    assert s.power_w == pytest.approx(110.0)
    assert s.speed_mps == pytest.approx(5.5)
    assert s.heart_rate_bpm == pytest.approx(141.0)
    assert s.cadence_rpm == pytest.approx(85.5)
    assert s.in_bounds is True


def test_rolling_average_smoothing_modes():
    series = _make_sample_series()
    # At t=8: instant power = 650
    inst = series.sample_at(8.0, smoothing="instant")
    assert inst.power_w == pytest.approx(650.0)

    # 3s trailing window at t=8 includes t=6 (350), t=7 (400), t=8 (650) -> avg 466.67
    s3 = series.sample_at(8.0, smoothing="3s")
    assert s3.power_w == pytest.approx((350 + 400 + 650) / 3.0, rel=1e-4)

    # 10s trailing window at t=10 includes t=1..10 (10 samples)
    expected_10s = sum([120, 140, 200, 250, 300, 350, 400, 650, 300, 250]) / 10.0
    s10 = series.sample_at(10.0, smoothing="10s")
    assert s10.power_w == pytest.approx(expected_10s, rel=1e-4)


def test_auto_highlight_detection():
    series = _make_sample_series()
    markers = series.detect_highlights()
    by_kind = {m.kind: m for m in markers}

    assert set(by_kind.keys()) == {"peak_power", "top_speed", "steepest_grade"}
    assert by_kind["peak_power"].elapsed_s == pytest.approx(8.0)
    assert by_kind["peak_power"].value == pytest.approx(650.0)
    assert by_kind["top_speed"].elapsed_s == pytest.approx(11.0)
    assert by_kind["top_speed"].value == pytest.approx(16.5)
    # Steepest 3s grade peaks around t=6 (10, 12, 11 -> avg 11.0%)
    assert by_kind["steepest_grade"].elapsed_s == pytest.approx(6.0)
    assert by_kind["steepest_grade"].value == pytest.approx(11.0)


def test_missing_fields_graceful_handling():
    base_ts = 1_700_000_000.0
    # Only speed & elapsed timestamp — no power meter, no HR strap, no GPS
    pts = [
        TelemetryPoint(elapsed_s=0.0, timestamp=base_ts, speed_mps=4.0),
        TelemetryPoint(elapsed_s=2.0, timestamp=base_ts + 2.0, speed_mps=8.0),
    ]
    series = TelemetrySeries(pts)
    assert "speed" in series.available_sensors
    assert "power" not in series.available_sensors
    assert "heart_rate" not in series.available_sensors
    assert "gps" not in series.available_sensors

    s_inst = series.sample_at(1.0, smoothing="instant")
    assert s_inst.speed_mps == pytest.approx(6.0)

    # 3s rolling average at t=0 is 4.0 and at t=2 is mean(4.0, 8.0)=6.0 -> midpoint at t=1 is 5.0
    s = series.sample_at(1.0, smoothing="3s")
    assert s.speed_mps == pytest.approx(5.0)
    assert s.power_w is None
    assert s.heart_rate_bpm is None
    assert s.lat is None
    assert series.get_gps_track() == []

    highlights = series.detect_highlights()
    assert [m.kind for m in highlights] == ["top_speed"]


def test_parse_real_binary_fit_file_with_garmin_fit_sdk(tmp_path: Path):
    fit_file = _build_minimal_fit_file(tmp_path / "sample.fit")
    series = parse_fit_file(fit_file)

    assert len(series.points) == 3
    assert series.duration_s == pytest.approx(2.0)
    mid = series.sample_at(1.0, smoothing="instant")
    assert mid.power_w == pytest.approx(300.0)
    assert mid.heart_rate_bpm == pytest.approx(145.0)
    assert mid.speed_mps == pytest.approx(9.0)
