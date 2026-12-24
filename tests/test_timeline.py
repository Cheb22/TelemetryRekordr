"""Unit tests for app/timeline.py: trims, splits, transitions, speed ramps, source-time mapping, and PiP."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.fit_parser import TelemetryPoint, TelemetrySeries
from app.timeline import Timeline
from app.video_probe import MediaInfo


def _media(path: str, duration: float, start_dt: datetime, has_audio: bool = True) -> MediaInfo:
    return MediaInfo(
        path=path,
        width=1920,
        height=1080,
        fps=60.0,
        duration=duration,
        has_audio=has_audio,
        video_codec="h264",
        audio_codec="aac" if has_audio else None,
        creation_time=start_dt,
    )


def test_timeline_trims_speed_and_crossfade_timestamp_mapping():
    t0 = datetime(2026, 6, 1, 10, 0, 0, tzinfo=timezone.utc)
    t1 = t0 + timedelta(seconds=60)

    tl = Timeline()
    tl.add_clip(_media("clip1.mp4", 30.0, t0))
    tl.add_clip(_media("clip2.mp4", 20.0, t1), transition_in="fade", transition_duration=2.0)

    # Trim clip 0 to [5.0, 25.0] (20s source) at 2.0x speed -> 10.0s output
    tl.trim_clip(0, 5.0, 25.0)
    tl.set_clip_speed(0, 2.0)

    # Trim clip 1 to [2.0, 12.0] (10s source) at 0.5x slow-mo -> 20.0s output
    tl.trim_clip(1, 2.0, 12.0)
    tl.set_clip_speed(1, 0.5)

    # Total = 10.0 + 20.0 - 2.0 (fade overlap) = 28.0s
    assert tl.total_duration() == pytest.approx(28.0)

    segs = tl.segments()
    assert segs[0].timeline_start == pytest.approx(0.0)
    assert segs[0].timeline_end == pytest.approx(10.0)
    assert segs[1].timeline_start == pytest.approx(8.0)
    assert segs[1].timeline_end == pytest.approx(28.0)
    assert segs[1].xfade_offset == pytest.approx(8.0)

    # At t_out = 3.0s inside clip 0 (2x speed): source_time = 5.0 + 3.0 * 2.0 = 11.0s
    m0 = tl.map_timeline_time(3.0)
    assert m0 is not None
    assert m0.clip_index == 0
    assert m0.source_time_s == pytest.approx(11.0)
    assert m0.source_utc == pytest.approx(t0.timestamp() + 11.0)

    # Overlap is [8.0, 10.0]; midpoint is 9.0.
    # At t_out = 8.5 (first half of fade): still tracks clip 0 -> 5.0 + 8.5 * 2 = 22.0s
    m_pre = tl.map_timeline_time(8.5)
    assert m_pre is not None and m_pre.clip_index == 0
    assert m_pre.source_time_s == pytest.approx(22.0)

    # At t_out = 12.0 inside clip 1 (starts at 8.0, 0.5x speed): source_time = 2.0 + (12.0 - 8.0) * 0.5 = 4.0s
    m1 = tl.map_timeline_time(12.0)
    assert m1 is not None and m1.clip_index == 1
    assert m1.source_time_s == pytest.approx(4.0)
    assert m1.source_utc == pytest.approx(t1.timestamp() + 4.0)


def test_timeline_split_reorder_delete_and_highlight_projection():
    t0 = datetime(2026, 6, 1, 10, 0, 0, tzinfo=timezone.utc)
    tl = Timeline()
    tl.add_clip(_media("ride.mp4", 40.0, t0))

    # Split at t=15.0 -> [0..15] and [15..40]
    res = tl.split_clip_at(15.0)
    assert res is not None
    assert len(tl.clips) == 2
    assert tl.clips[0].out_point == pytest.approx(15.0)
    assert tl.clips[1].in_point == pytest.approx(15.0)
    assert tl.total_duration() == pytest.approx(40.0)

    # Speed up second half to 4x -> 25 / 4 = 6.25s; total = 21.25s
    tl.set_clip_speed(1, 4.0)
    assert tl.total_duration() == pytest.approx(21.25)

    # Highlight at UTC t0 + 23s (8s into clip 1 -> 15 + 8/4 = 17.0s on timeline)
    base = t0.timestamp()
    pts = [
        TelemetryPoint(0.0, base + i, power_w=900.0 if i == 23 else 150.0, speed_mps=8.0)
        for i in range(35)
    ]
    series = TelemetrySeries(pts)
    projected = tl.project_highlights(series)
    pwr_hl = next(h for h in projected if h.marker.kind == "peak_power")
    assert pwr_hl.timeline_time_s == pytest.approx(17.0)

    # Reorder and delete
    tl.move_clip(1, 0)
    assert tl.clips[0].in_point == pytest.approx(15.0)
    tl.remove_clip(0)
    assert len(tl.clips) == 1
    assert tl.clips[0].in_point == pytest.approx(0.0)


def test_pip_auto_alignment_by_creation_time():
    t0 = datetime(2026, 6, 1, 10, 0, 0, tzinfo=timezone.utc)
    t_rear = t0 + timedelta(seconds=12.5)

    tl = Timeline()
    tl.add_clip(_media("front.mp4", 60.0, t0))
    pip = tl.auto_align_pip(_media("rear.mp4", 50.0, t_rear))

    assert pip.timeline_offset_s == pytest.approx(12.5)
    assert pip.source_time_at(10.0) is None
    assert pip.source_time_at(20.0) == pytest.approx(7.5)
