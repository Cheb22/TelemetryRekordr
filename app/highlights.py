"""Auto-create action-packed cycling highlights reels (16:9 / 9:16 quick cuts) from telemetry or video motion."""

from __future__ import annotations

import copy
import logging
import math
import subprocess
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from app.fit_parser import TelemetrySample, TelemetrySeries
from app.paths import get_ffmpeg_path
from app.stabilizer import _no_window_kwargs
from app.timeline import IntroOutroSettings, Timeline, TimelineClip

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class HighlightMediumPreset:
    """Optimal duration, aspect ratio, and cut pace for a social / cycling platform."""

    id: str
    name: str
    target_duration_s: float
    cut_duration_s: float
    aspect_ratio: str  # "16:9" or "9:16"
    description: str


HIGHLIGHT_MEDIUM_PRESETS: Dict[str, HighlightMediumPreset] = {
    "strava_30s": HighlightMediumPreset(
        id="strava_30s",
        name="Strava Highlight — 30s (16:9)",
        target_duration_s=30.0,
        cut_duration_s=3.0,
        aspect_ratio="16:9",
        description="Matches Strava's 30-second ride video limit with dynamic 3s action cuts",
    ),
    "ig_reels_20s": HighlightMediumPreset(
        id="ig_reels_20s",
        name="Instagram Reels — 20s (9:16)",
        target_duration_s=20.0,
        cut_duration_s=2.2,
        aspect_ratio="9:16",
        description="High-retention vertical Reels sweet spot with punchy 2.2s quick cuts",
    ),
    "ig_feed_45s": HighlightMediumPreset(
        id="ig_feed_45s",
        name="Instagram Feed — 45s (16:9)",
        target_duration_s=45.0,
        cut_duration_s=3.0,
        aspect_ratio="16:9",
        description="Widescreen Instagram feed / carousel cycling edit",
    ),
    "yt_shorts_35s": HighlightMediumPreset(
        id="yt_shorts_35s",
        name="YouTube Shorts — 35s (9:16)",
        target_duration_s=35.0,
        cut_duration_s=2.5,
        aspect_ratio="9:16",
        description="Optimal YouTube Shorts retention length in vertical 9:16",
    ),
    "yt_recap_60s": HighlightMediumPreset(
        id="yt_recap_60s",
        name="YouTube Highlight — 60s (16:9)",
        target_duration_s=60.0,
        cut_duration_s=3.5,
        aspect_ratio="16:9",
        description="Full 1-minute widescreen cycling recap",
    ),
    "tiktok_15s": HighlightMediumPreset(
        id="tiktok_15s",
        name="TikTok / X Teaser — 15s (9:16)",
        target_duration_s=15.0,
        cut_duration_s=2.0,
        aspect_ratio="9:16",
        description="Rapid-fire 15s vertical action teaser",
    ),
}


@dataclass
class HighlightReelConfig:
    """User-configurable settings for generating a quick-cut action highlights reel."""

    medium: str = "strava_30s"
    target_duration_s: float = 30.0  # 10..120s (default 30s Strava)
    cut_duration_s: float = 3.0  # 1.5..6.0s per quick cut (default 3.0s)
    aspect_ratio: str = "16:9"  # "16:9" or "9:16"
    transition: str = "none"  # "none" (snappy hard cuts), "dissolve", "fade"
    transition_duration: float = 0.25  # seconds when transition != "none"
    chronological: bool = True  # Keep ride story order vs peak-energy-first
    fade_in_s: float = 1.5  # 0.0..3.0s definable intro fade-in (and start logo window)
    fade_out_s: float = 1.5  # 0.0..3.0s definable outro fade-out (and end logo window)
    intro_logo_path: Optional[str] = None
    outro_logo_path: Optional[str] = None
    logo_scale: float = 0.30
    ftp_watts: int = 250
    max_hr: int = 190
    units: str = "metric"

    def apply_medium(self, medium_id: str) -> None:
        preset = HIGHLIGHT_MEDIUM_PRESETS.get(medium_id)
        if preset is None:
            raise ValueError(f"Unknown highlight medium preset: {medium_id}")
        self.medium = preset.id
        self.target_duration_s = preset.target_duration_s
        self.cut_duration_s = preset.cut_duration_s
        self.aspect_ratio = preset.aspect_ratio


@dataclass(frozen=True)
class ActionMoment:
    """Single selected high-action highlight segment from a source clip."""

    clip_index: int
    source_path: str
    center_source_s: float
    in_point: float
    out_point: float
    score: float
    category: str  # "power", "speed", "descent", "climb", "corner", "hr", "motion"
    label: str


@dataclass
class HighlightReelResult:
    """Generated quick-cut highlights timeline and metadata summary."""

    timeline: Timeline
    moments: List[ActionMoment] = field(default_factory=list)
    total_duration_s: float = 0.0
    used_telemetry: bool = False
    summary: str = ""


def _bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Compute initial compass bearing in degrees [0, 360) between two GPS points."""
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


def _angle_diff_deg(a: float, b: float) -> float:
    d = abs(a - b) % 360.0
    return 360.0 - d if d > 180.0 else d


def _percentile(vals: Sequence[float], pct: float, default: float) -> float:
    if not vals:
        return default
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(round((pct / 100.0) * (len(s) - 1)))))
    return float(s[idx])


@dataclass
class _ScoredSample:
    clip_index: int
    source_time_s: float
    global_order_s: float
    score: float
    category: str
    label: str


def _score_timeline_from_telemetry(
    timeline: Timeline,
    series: TelemetrySeries,
    cfg: HighlightReelConfig,
) -> List[_ScoredSample]:
    """Score every 1-second slice across the timeline using cycling telemetry dynamics."""
    segs = timeline.segments()
    if not segs:
        return []

    raw_rows: List[Tuple[int, float, float, TelemetrySample]] = []
    global_t = 0.0
    for seg in segs:
        clip = seg.clip
        start_s = max(0.0, clip.in_point)
        end_s = clip.out_point if clip.out_point is not None else clip.media_info.duration
        span = max(0.0, end_s - start_s)
        n_steps = max(1, int(math.floor(span)))
        for k in range(n_steps):
            src_t = start_s + k + 0.5
            if src_t > end_s:
                src_t = max(start_s, end_s - 0.1)
            tl_t = seg.timeline_start + ((src_t - start_s) / max(0.1, clip.speed))
            mapping = timeline.map_timeline_time(tl_t)
            sample: Optional[TelemetrySample] = None
            if mapping is not None and mapping.source_utc is not None:
                sample = series.sample_at_utc(
                    mapping.source_utc,
                    offset_s=timeline.telemetry_offset_s,
                    smoothing="3s",
                )
            elif series.duration_s > 0:
                sample = series.sample_at(tl_t + timeline.telemetry_offset_s, smoothing="3s")
            if sample is not None and sample.in_bounds:
                raw_rows.append((seg.clip_index, src_t, global_t + k, sample))
        global_t += span

    # Check if telemetry actually contains meaningful cycling metrics
    powers = [r[3].power_w for r in raw_rows if r[3].power_w is not None and r[3].power_w > 0]
    speeds = [r[3].speed_mps for r in raw_rows if r[3].speed_mps is not None and r[3].speed_mps > 0.5]
    grades = [r[3].grade_pct for r in raw_rows if r[3].grade_pct is not None]
    hrs = [r[3].heart_rate_bpm for r in raw_rows if r[3].heart_rate_bpm is not None and r[3].heart_rate_bpm > 40]

    if len(raw_rows) < 3 or (not powers and not speeds and not grades and not hrs):
        return []

    p95_power = max(float(cfg.ftp_watts), _percentile(powers, 95, float(cfg.ftp_watts)), 150.0)
    p95_speed = max(_percentile(speeds, 95, 11.0), 6.0)
    imperial = cfg.units == "imperial"

    # Compute GPS cornering turn rate (deg/s) between adjacent samples within the same clip
    turn_rates: List[float] = [0.0] * len(raw_rows)
    prev_bearing: Optional[float] = None
    for i in range(1, len(raw_rows)):
        c_prev, t_prev, _, s_prev = raw_rows[i - 1]
        c_cur, t_cur, _, s_cur = raw_rows[i]
        dt = t_cur - t_prev
        if (
            c_cur == c_prev
            and 0.2 <= dt <= 3.0
            and s_prev.lat is not None
            and s_prev.lon is not None
            and s_cur.lat is not None
            and s_cur.lon is not None
            and (abs(s_cur.lat - s_prev.lat) + abs(s_cur.lon - s_prev.lon)) > 1e-6
        ):
            brg = _bearing_deg(s_prev.lat, s_prev.lon, s_cur.lat, s_cur.lon)
            if prev_bearing is not None:
                turn_rates[i] = _angle_diff_deg(brg, prev_bearing) / dt
            prev_bearing = brg
        else:
            prev_bearing = None

    # Compute per-second cycling action scores + reason tags
    raw_scores: List[float] = []
    cats: List[str] = []
    labels: List[str] = []

    for i, (_ci, _st, _gt, s) in enumerate(raw_rows):
        # 1. Power & sprint surge
        p_score = 0.0
        if s.power_w is not None and s.power_w > 0:
            base_p = min(1.3, s.power_w / p95_power)
            # Local 8s surge detection
            w0 = max(0, i - 8)
            prev_ps = [raw_rows[j][3].power_w for j in range(w0, i) if raw_rows[j][3].power_w is not None]
            surge_bonus = 0.0
            if prev_ps:
                mean_prev = sum(prev_ps) / len(prev_ps)
                if s.power_w > mean_prev * 1.28 and (s.power_w - mean_prev) >= 60.0:
                    surge_bonus = min(0.40, (s.power_w - mean_prev) / max(120.0, float(cfg.ftp_watts)))
            p_score = min(1.4, base_p + surge_bonus)

        # 2. High speed & fast descent thrill
        spd_score = 0.0
        desc_score = 0.0
        if s.speed_mps is not None and s.speed_mps > 0.5:
            spd_score = min(1.3, s.speed_mps / p95_speed)
            if s.grade_pct is not None and s.grade_pct <= -3.5 and s.speed_mps >= p95_speed * 0.72:
                desc_score = min(1.4, spd_score + min(0.45, abs(s.grade_pct) / 14.0))

        # 3. Steep climb effort
        climb_score = 0.0
        if s.grade_pct is not None and s.grade_pct >= 4.0:
            climb_score = min(1.3, (s.grade_pct - 2.5) / 8.5)
            if s.power_w is not None and s.power_w >= cfg.ftp_watts * 0.9:
                climb_score = min(1.4, climb_score + 0.20)

        # 4. Technical cornering / hairpins (turn rate * speed)
        corner_score = 0.0
        if turn_rates[i] >= 8.0 and (s.speed_mps or 0.0) >= 4.0:
            corner_score = min(1.35, (turn_rates[i] * (s.speed_mps or 0.0)) / 220.0)

        # 5. Peak HR effort
        hr_score = 0.0
        if s.heart_rate_bpm is not None and cfg.max_hr > 0:
            ratio = s.heart_rate_bpm / float(cfg.max_hr)
            if ratio >= 0.78:
                hr_score = min(1.2, (ratio - 0.72) / 0.25)

        total = (
            0.34 * p_score
            + 0.24 * max(spd_score, desc_score)
            + 0.16 * climb_score
            + 0.16 * corner_score
            + 0.10 * hr_score
        )
        # Boost standout peak moments so genuinely exciting efforts jump ahead of steady cruising
        peak_driver = max(p_score, desc_score, spd_score, climb_score, corner_score, hr_score)
        total = 0.65 * total + 0.35 * peak_driver

        # Label strongest action driver
        spd_val = (s.speed_mps * 2.23693629 if imperial else s.speed_mps * 3.6) if s.speed_mps else 0.0
        spd_unit = "mph" if imperial else "km/h"
        drivers = [
            (p_score * 1.05, "power", f"Sprint {s.power_w:.0f}W" if s.power_w else "Peak Power"),
            (desc_score * 1.08, "descent", f"Descent {spd_val:.0f} {spd_unit}" if s.speed_mps else "Fast Descent"),
            (spd_score * 0.96, "speed", f"Top Speed {spd_val:.0f} {spd_unit}" if s.speed_mps else "Top Speed"),
            (climb_score * 1.02, "climb", f"Climb +{s.grade_pct:.1f}%" if s.grade_pct else "Steep Climb"),
            (corner_score * 1.04, "corner", f"Fast Corner ({spd_val:.0f} {spd_unit})" if s.speed_mps else "Fast Corner"),
            (hr_score * 0.85, "hr", f"Max Effort {s.heart_rate_bpm:.0f} bpm" if s.heart_rate_bpm else "Max Effort"),
        ]
        drivers.sort(key=lambda d: d[0], reverse=True)
        best_cat, best_lbl = drivers[0][1], drivers[0][2]

        raw_scores.append(total)
        cats.append(best_cat)
        labels.append(best_lbl)

    # Smooth score over a 3-second centered window to favor sustained action over 1s glitches
    out: List[_ScoredSample] = []
    n = len(raw_rows)
    for i in range(n):
        c_idx, src_t, g_t, _ = raw_rows[i]
        lo = max(0, i - 1)
        hi = min(n, i + 2)
        same_clip_scores = [raw_scores[j] for j in range(lo, hi) if raw_rows[j][0] == c_idx]
        sm_score = sum(same_clip_scores) / max(1, len(same_clip_scores))
        out.append(
            _ScoredSample(
                clip_index=c_idx,
                source_time_s=src_t,
                global_order_s=g_t,
                score=sm_score,
                category=cats[i],
                label=labels[i],
            )
        )
    return out


def _score_clip_visual_motion(
    clip: TimelineClip,
    clip_index: int,
    global_offset_s: float,
    ffmpeg_bin: Optional[str] = None,
    max_probe_s: float = 360.0,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> List[_ScoredSample]:
    """Fast low-res grayscale frame-difference motion scan when no .fit telemetry is loaded."""
    start_s = max(0.0, clip.in_point)
    end_s = clip.out_point if clip.out_point is not None else clip.media_info.duration
    span = max(0.0, end_s - start_s)
    if span < 0.5:
        return []

    probe_dur = min(span, max_probe_s)
    sample_fps = 2.0
    w, h = 96, 54
    frame_bytes = w * h

    cmd = [
        ffmpeg_bin or get_ffmpeg_path(),
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{start_s:.3f}",
        "-t",
        f"{probe_dur:.3f}",
        "-i",
        clip.source_path,
        "-an",
        "-vf",
        f"fps={sample_fps},scale={w}:{h},format=gray",
        "-f",
        "rawvideo",
        "pipe:1",
    ]
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            **_no_window_kwargs(),
        )
    except OSError:
        return []

    diffs: List[float] = []
    prev_arr: Optional[np.ndarray] = None
    try:
        assert proc.stdout is not None
        while True:
            if cancel_check is not None and cancel_check():
                proc.terminate()
                return []
            raw = proc.stdout.read(frame_bytes)
            if len(raw) < frame_bytes:
                break
            cur = np.frombuffer(raw, dtype=np.uint8).astype(np.float32)
            if prev_arr is not None:
                # Mean absolute frame diff + subtle spatial contrast energy
                motion = float(np.mean(np.abs(cur - prev_arr))) / 255.0
                contrast = float(np.std(cur)) / 128.0
                diffs.append(motion * 0.85 + contrast * 0.15)
            else:
                diffs.append(0.0)
            prev_arr = cur
    finally:
        proc.wait()

    if not diffs:
        return []

    # Collapse 2 Hz diffs into 1-second buckets
    out: List[_ScoredSample] = []
    n_sec = max(1, int(len(diffs) // sample_fps))
    for sec in range(n_sec):
        i0 = int(sec * sample_fps)
        i1 = min(len(diffs), int((sec + 1) * sample_fps))
        val = sum(diffs[i0:i1]) / max(1, i1 - i0)
        out.append(
            _ScoredSample(
                clip_index=clip_index,
                source_time_s=start_s + sec + 0.5,
                global_order_s=global_offset_s + sec,
                score=val,
                category="motion",
                label="High Action",
            )
        )
    return out


def _evenly_spaced_fallback_samples(timeline: Timeline) -> List[_ScoredSample]:
    """Deterministic fallback samples spread across all clips if both telemetry and motion scan fail."""
    segs = timeline.segments()
    out: List[_ScoredSample] = []
    g_t = 0.0
    for seg in segs:
        clip = seg.clip
        start_s = max(0.0, clip.in_point)
        end_s = clip.out_point if clip.out_point is not None else clip.media_info.duration
        span = max(0.0, end_s - start_s)
        n = max(1, int(math.floor(span)))
        for k in range(n):
            # Mildly prefer middle sections of clips over start/end fumbling with the GoPro button
            pos = (k + 0.5) / float(max(1, n))
            center_bias = 1.0 - abs(pos - 0.5) * 0.6
            out.append(
                _ScoredSample(
                    clip_index=seg.clip_index,
                    source_time_s=start_s + k + 0.5,
                    global_order_s=g_t + k,
                    score=center_bias,
                    category="motion",
                    label="Action Highlight",
                )
            )
        g_t += span
    return out


def generate_highlights_reel(
    timeline: Timeline,
    series: Optional[TelemetrySeries] = None,
    config: Optional[HighlightReelConfig] = None,
    ffmpeg_bin: Optional[str] = None,
    progress_cb: Optional[Callable[[float, str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> HighlightReelResult:
    """Analyze the timeline and construct an action-packed quick-cut highlights Timeline.

    Uses cycling `.fit` telemetry (power surges, top speeds, fast descents, steep climbs,
    GPS cornering rate, peak HR) when available, and falls back to fast FFmpeg visual
    motion-energy analysis when no `.fit` file is loaded.
    """
    cfg = config or HighlightReelConfig()
    segs = timeline.segments()
    if not segs:
        raise ValueError("Import at least one video clip before creating a Highlights Reel.")

    target_dur = max(6.0, min(180.0, float(cfg.target_duration_s)))
    cut_dur = max(1.5, min(8.0, float(cfg.cut_duration_s)))
    xfade = float(cfg.transition_duration) if cfg.transition != "none" else 0.0
    xfade = min(xfade, cut_dur * 0.35)

    # Pre-build IntroOutroSettings so logo slates before/after the video are budgeted inside target_dur
    intro_outro = IntroOutroSettings(
        fade_in_s=cfg.fade_in_s,
        fade_out_s=cfg.fade_out_s,
        intro_logo_path=cfg.intro_logo_path,
        outro_logo_path=cfg.outro_logo_path,
        logo_duration_s=max(2.0, cfg.fade_in_s, cfg.fade_out_s),
        logo_scale=cfg.logo_scale,
    )
    slate_budget_s = intro_outro.intro_slate_s() + intro_outro.outro_slate_s()
    video_target_dur = max(4.0, target_dur - slate_budget_s)

    # 1. Score action across all clips
    used_telemetry = False
    scored: List[_ScoredSample] = []

    if series is not None and series.duration_s > 0:
        if progress_cb:
            progress_cb(0.20, "Scoring cycling telemetry (power, speed, climbs, corners)…")
        scored = _score_timeline_from_telemetry(timeline, series, cfg)
        used_telemetry = len(scored) >= 3

    if not used_telemetry:
        if progress_cb:
            progress_cb(0.15, "Scanning clips for high-motion action moments…")
        g_t = 0.0
        for idx, seg in enumerate(segs):
            if cancel_check is not None and cancel_check():
                raise RuntimeError("Highlights generation cancelled.")
            clip = seg.clip
            start_s = max(0.0, clip.in_point)
            end_s = clip.out_point if clip.out_point is not None else clip.media_info.duration
            span = max(0.0, end_s - start_s)
            if progress_cb:
                progress_cb(
                    0.15 + 0.65 * (idx / float(max(1, len(segs)))),
                    f"Scanning clip {idx + 1}/{len(segs)} for action…",
                )
            scored.extend(
                _score_clip_visual_motion(
                    clip,
                    seg.clip_index,
                    g_t,
                    ffmpeg_bin=ffmpeg_bin,
                    cancel_check=cancel_check,
                )
            )
            g_t += span

    if not scored:
        scored = _evenly_spaced_fallback_samples(timeline)

    if progress_cb:
        progress_cb(0.85, "Selecting top action cuts & building timeline…")

    # Total available raw footage across clips
    clip_bounds: Dict[int, Tuple[float, float]] = {}
    total_avail = 0.0
    for seg in segs:
        c = seg.clip
        lo = max(0.0, c.in_point)
        hi = c.out_point if c.out_point is not None else c.media_info.duration
        clip_bounds[seg.clip_index] = (lo, hi)
        total_avail += max(0.0, hi - lo)

    # Effective duration per added cut (accounting for transition overlap & pre/post logo slates)
    eff_step = max(0.8, cut_dur - xfade)
    effective_target = min(video_target_dur, total_avail)
    desired_cuts = max(1, int(round((effective_target + xfade) / eff_step)))
    desired_cuts = max(1, min(desired_cuts, max(1, int(total_avail // max(1.2, cut_dur * 0.6)))))

    # 2. Greedy diverse peak selection with adaptive spacing
    selected_moments: List[ActionMoment] = []
    used_intervals: Dict[int, List[Tuple[float, float]]] = {}
    cat_counts: Dict[str, int] = {}

    # Try progressively tighter spacing passes so we spread cuts across the ride first,
    # and only relax if the ride is short.
    ideal_gap = max(cut_dur * 1.4, total_avail / max(1.0, desired_cuts * 2.1))
    spacing_passes = [ideal_gap, cut_dur * 0.75, 0.25]

    for min_gap in spacing_passes:
        if len(selected_moments) >= desired_cuts:
            break
        while len(selected_moments) < desired_cuts:
            best_cand: Optional[Tuple[float, _ScoredSample, float, float]] = None
            for cand in scored:
                lo_b, hi_b = clip_bounds[cand.clip_index]
                clip_span = hi_b - lo_b
                if clip_span < 1.0:
                    continue
                seg_len = min(cut_dur, clip_span)
                in_p = max(lo_b, cand.source_time_s - seg_len * 0.5)
                out_p = in_p + seg_len
                if out_p > hi_b:
                    out_p = hi_b
                    in_p = max(lo_b, out_p - seg_len)

                # Reject if overlapping or within min_gap of an already selected cut in the same clip
                conflict = False
                for ex_in, ex_out in used_intervals.get(cand.clip_index, ()):
                    if not (out_p + min_gap <= ex_in or in_p >= ex_out + min_gap):
                        conflict = True
                        break
                if conflict:
                    continue

                # Mild diversity boost for under-represented action types
                diversity_mult = 1.14 if cat_counts.get(cand.category, 0) == 0 else (
                    1.05 if cat_counts.get(cand.category, 0) == 1 else 1.0
                )
                eff_score = cand.score * diversity_mult
                if best_cand is None or eff_score > best_cand[0]:
                    best_cand = (eff_score, cand, in_p, out_p)

            if best_cand is None:
                break

            _, chosen, in_p, out_p = best_cand
            src_clip = timeline.clips[chosen.clip_index]
            selected_moments.append(
                ActionMoment(
                    clip_index=chosen.clip_index,
                    source_path=src_clip.source_path,
                    center_source_s=chosen.source_time_s,
                    in_point=round(in_p, 3),
                    out_point=round(out_p, 3),
                    score=round(chosen.score, 3),
                    category=chosen.category,
                    label=chosen.label,
                )
            )
            used_intervals.setdefault(chosen.clip_index, []).append((in_p, out_p))
            cat_counts[chosen.category] = cat_counts.get(chosen.category, 0) + 1

    if not selected_moments:
        raise RuntimeError("Could not find valid highlight segments in the current clips.")

    # Order cuts chronologically (natural ride story) or peak-first
    if cfg.chronological:
        selected_moments.sort(key=lambda m: (m.clip_index, m.in_point))
    else:
        selected_moments.sort(key=lambda m: m.score, reverse=True)

    # 3. Assemble the quick-cut highlights Timeline with intro/outro fades & logos
    reel = Timeline(
        telemetry_offset_s=timeline.telemetry_offset_s,
        gopro_audio_volume=timeline.gopro_audio_volume,
        audio_track=copy.deepcopy(timeline.audio_track) if timeline.audio_track is not None else None,
        pip_clip=copy.deepcopy(timeline.pip_clip) if timeline.pip_clip is not None else None,
        intro_outro=intro_outro,
    )

    for idx, moment in enumerate(selected_moments):
        orig = timeline.clips[moment.clip_index]
        # transition_in applies to incoming clips (idx > 0)
        tr = "none" if idx == 0 else cfg.transition
        tr_dur = 0.0 if tr == "none" else xfade
        reel.clips.append(
            TimelineClip(
                source_path=orig.source_path,
                media_info=copy.deepcopy(orig.media_info),
                in_point=moment.in_point,
                out_point=moment.out_point,
                speed=1.0,
                transition_in=tr,
                transition_duration=tr_dur,
                label=f"#{idx + 1} {moment.label}",
            )
        )

    # Fine-tune final clip duration slightly if we overshot video_target_dur
    cur_vid = reel.total_duration()
    if cur_vid > video_target_dur + 0.4 and reel.clips:
        excess = cur_vid - video_target_dur
        last_clip = reel.clips[-1]
        assert last_clip.out_point is not None
        min_keep = max(1.2, xfade + 0.5)
        if (last_clip.out_point - last_clip.in_point) - excess >= min_keep:
            last_clip.out_point = round(last_clip.out_point - excess, 3)

    final_dur = reel.output_duration()
    # Top 3 distinct highlight badges for status summary
    top_labels: List[str] = []
    for m in sorted(selected_moments, key=lambda x: x.score, reverse=True):
        if m.label not in top_labels:
            top_labels.append(m.label)
        if len(top_labels) >= 3:
            break

    mode_src = "telemetry" if used_telemetry else "motion"
    extras: List[str] = []
    if intro_outro.has_fades():
        extras.append(f"fade {intro_outro.fade_in_s:.1f}s/{intro_outro.fade_out_s:.1f}s")
    if intro_outro.intro_logo_path and intro_outro.outro_logo_path:
        extras.append("start+end logo")
    elif intro_outro.intro_logo_path:
        extras.append("start logo")
    elif intro_outro.outro_logo_path:
        extras.append("end logo")
    extras_str = (", " + ", ".join(extras)) if extras else ""
    tags_str = " · ".join(top_labels)
    summary = (
        f"Built {final_dur:.1f}s Highlights ({len(reel.clips)} cuts, {cfg.aspect_ratio}, {mode_src}{extras_str})"
        + (f": {tags_str}" if tags_str else "")
    )
    if progress_cb:
        progress_cb(1.0, summary)

    return HighlightReelResult(
        timeline=reel,
        moments=selected_moments,
        total_duration_s=final_dur,
        used_telemetry=used_telemetry,
        summary=summary,
    )
