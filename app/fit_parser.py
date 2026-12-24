"""Garmin / Wahoo .fit telemetry decoder, interpolator, smoother, and highlight detector."""

from __future__ import annotations

import bisect
import logging
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

SEMICIRCLES_TO_DEGREES = 180.0 / (2**31)
EARTH_RADIUS_M = 6_371_000.0

SMOOTHING_WINDOWS: Dict[str, float] = {
    "instant": 0.0,
    "3s": 3.0,
    "10s": 10.0,
}


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Return great-circle distance in meters between two WGS84 coordinates."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = (
        math.sin(dphi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    )
    return 2.0 * EARTH_RADIUS_M * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


@dataclass(frozen=True)
class TelemetryPoint:
    """Single normalized telemetry record at a recorded timestamp."""

    elapsed_s: float
    timestamp: float  # UTC epoch seconds
    lat: Optional[float] = None
    lon: Optional[float] = None
    speed_mps: Optional[float] = None
    power_w: Optional[float] = None
    cadence_rpm: Optional[float] = None
    heart_rate_bpm: Optional[float] = None
    altitude_m: Optional[float] = None
    grade_pct: Optional[float] = None
    distance_m: Optional[float] = None


@dataclass(frozen=True)
class TelemetrySample:
    """Interpolated (and optionally smoothed) telemetry values at an arbitrary time."""

    elapsed_s: float
    timestamp: float
    lat: Optional[float] = None
    lon: Optional[float] = None
    speed_mps: Optional[float] = None
    power_w: Optional[float] = None
    cadence_rpm: Optional[float] = None
    heart_rate_bpm: Optional[float] = None
    altitude_m: Optional[float] = None
    grade_pct: Optional[float] = None
    distance_m: Optional[float] = None
    in_bounds: bool = True


@dataclass(frozen=True)
class HighlightMarker:
    """Auto-detected telemetry highlight point."""

    kind: str  # "peak_power", "top_speed", "steepest_grade"
    elapsed_s: float
    timestamp: float
    value: float
    label: str
    unit: str


def _lerp_opt(a: Optional[float], b: Optional[float], alpha: float) -> Optional[float]:
    if a is not None and b is not None:
        return a + (b - a) * alpha
    if a is not None and alpha <= 0.5:
        return a
    if b is not None and alpha > 0.5:
        return b
    return a if a is not None else b


def _normalize_smoothing(smoothing: str) -> str:
    key = (smoothing or "instant").strip().lower()
    if key in SMOOTHING_WINDOWS:
        return key
    raise ValueError(f"Unsupported smoothing mode '{smoothing}'. Expected one of {tuple(SMOOTHING_WINDOWS)}.")


def _compute_derived_grades(points: List[TelemetryPoint]) -> List[TelemetryPoint]:
    """Fill missing grade_pct values using smoothed altitude/distance deltas."""
    n = len(points)
    if n < 2:
        return points

    # Check if native grades are already largely present.
    native_count = sum(1 for p in points if p.grade_pct is not None)
    if native_count >= n * 0.5:
        return points

    updated: List[TelemetryPoint] = []
    window_half = 3  # ~6s symmetric window reduces 1Hz barometric/GPS noise

    for i, pt in enumerate(points):
        if pt.grade_pct is not None:
            updated.append(pt)
            continue

        lo = max(0, i - window_half)
        hi = min(n - 1, i + window_half)
        p_lo = points[lo]
        p_hi = points[hi]
        grade: Optional[float] = None

        if (
            p_lo.altitude_m is not None
            and p_hi.altitude_m is not None
            and p_lo.distance_m is not None
            and p_hi.distance_m is not None
        ):
            dd = p_hi.distance_m - p_lo.distance_m
            if dd >= 5.0:
                da = p_hi.altitude_m - p_lo.altitude_m
                raw_grade = (da / dd) * 100.0
                grade = max(-35.0, min(35.0, raw_grade))
            else:
                grade = 0.0

        updated.append(
            TelemetryPoint(
                elapsed_s=pt.elapsed_s,
                timestamp=pt.timestamp,
                lat=pt.lat,
                lon=pt.lon,
                speed_mps=pt.speed_mps,
                power_w=pt.power_w,
                cadence_rpm=pt.cadence_rpm,
                heart_rate_bpm=pt.heart_rate_bpm,
                altitude_m=pt.altitude_m,
                grade_pct=grade,
                distance_m=pt.distance_m,
            )
        )
    return updated


class TelemetrySeries:
    """Time-indexed telemetry series with linear interpolation, smoothing, and highlights."""

    def __init__(
        self,
        points: Sequence[TelemetryPoint],
        source_path: Optional[str] = None,
    ) -> None:
        if not points:
            raise ValueError("TelemetrySeries requires at least one TelemetryPoint.")

        sorted_pts = sorted(points, key=lambda p: p.timestamp)
        start_ts = sorted_pts[0].timestamp

        # Normalize elapsed_s relative to first point and collapse exact duplicate timestamps.
        deduped: List[TelemetryPoint] = []
        for pt in sorted_pts:
            norm = TelemetryPoint(
                elapsed_s=pt.timestamp - start_ts,
                timestamp=pt.timestamp,
                lat=pt.lat,
                lon=pt.lon,
                speed_mps=pt.speed_mps,
                power_w=pt.power_w,
                cadence_rpm=pt.cadence_rpm,
                heart_rate_bpm=pt.heart_rate_bpm,
                altitude_m=pt.altitude_m,
                grade_pct=pt.grade_pct,
                distance_m=pt.distance_m,
            )
            if deduped and norm.elapsed_s == deduped[-1].elapsed_s:
                deduped[-1] = norm
            else:
                deduped.append(norm)

        self.points: List[TelemetryPoint] = _compute_derived_grades(deduped)
        self.times: List[float] = [p.elapsed_s for p in self.points]
        self.start_timestamp: float = start_ts
        self.duration_s: float = self.times[-1] if self.times else 0.0
        self.source_path: Optional[str] = source_path

        self._smoothed_cache: Dict[str, Tuple[List[Optional[float]], List[Optional[float]], List[Optional[float]]]] = {}
        self.available_sensors: set[str] = self._detect_available_sensors()

    def _detect_available_sensors(self) -> set[str]:
        sensors: set[str] = set()
        for pt in self.points:
            if pt.lat is not None and pt.lon is not None:
                sensors.add("gps")
            if pt.speed_mps is not None:
                sensors.add("speed")
            if pt.power_w is not None:
                sensors.add("power")
            if pt.cadence_rpm is not None:
                sensors.add("cadence")
            if pt.heart_rate_bpm is not None:
                sensors.add("heart_rate")
            if pt.altitude_m is not None:
                sensors.add("altitude")
            if pt.grade_pct is not None:
                sensors.add("grade")
            if pt.distance_m is not None:
                sensors.add("distance")
        return sensors

    @property
    def start_datetime(self) -> datetime:
        return datetime.fromtimestamp(self.start_timestamp, tz=timezone.utc)

    def _get_smoothed_arrays(
        self, smoothing: str
    ) -> Tuple[List[Optional[float]], List[Optional[float]], List[Optional[float]]]:
        """Return rolling-averaged (power, speed, grade) arrays aligned with self.points."""
        mode = _normalize_smoothing(smoothing)
        cached = self._smoothed_cache.get(mode)
        if cached is not None:
            return cached

        window_s = SMOOTHING_WINDOWS[mode]
        if window_s <= 0.0:
            result = (
                [p.power_w for p in self.points],
                [p.speed_mps for p in self.points],
                [p.grade_pct for p in self.points],
            )
            self._smoothed_cache[mode] = result
            return result

        powers: List[Optional[float]] = []
        speeds: List[Optional[float]] = []
        grades: List[Optional[float]] = []

        left = 0
        power_sum = 0.0
        power_cnt = 0
        speed_sum = 0.0
        speed_cnt = 0
        grade_sum = 0.0
        grade_cnt = 0

        for right, pt in enumerate(self.points):
            if pt.power_w is not None:
                power_sum += pt.power_w
                power_cnt += 1
            if pt.speed_mps is not None:
                speed_sum += pt.speed_mps
                speed_cnt += 1
            if pt.grade_pct is not None:
                grade_sum += pt.grade_pct
                grade_cnt += 1

            # Include points strictly within [t - window_s, t] (rolling trailing window)
            cutoff = pt.elapsed_s - window_s
            while left < right and self.times[left] <= cutoff:
                old = self.points[left]
                if old.power_w is not None:
                    power_sum -= old.power_w
                    power_cnt -= 1
                if old.speed_mps is not None:
                    speed_sum -= old.speed_mps
                    speed_cnt -= 1
                if old.grade_pct is not None:
                    grade_sum -= old.grade_pct
                    grade_cnt -= 1
                left += 1

            powers.append(power_sum / power_cnt if power_cnt > 0 else None)
            speeds.append(speed_sum / speed_cnt if speed_cnt > 0 else None)
            grades.append(grade_sum / grade_cnt if grade_cnt > 0 else None)

        result = (powers, speeds, grades)
        self._smoothed_cache[mode] = result
        return result

    def sample_at(self, elapsed_s: float, smoothing: str = "instant") -> TelemetrySample:
        """Linearly interpolate telemetry at elapsed_s seconds from activity start."""
        mode = _normalize_smoothing(smoothing)
        powers, speeds, grades = self._get_smoothed_arrays(mode)

        in_bounds = 0.0 <= elapsed_s <= self.duration_s
        if elapsed_s <= self.times[0]:
            p0 = self.points[0]
            return TelemetrySample(
                elapsed_s=elapsed_s,
                timestamp=self.start_timestamp + elapsed_s,
                lat=p0.lat,
                lon=p0.lon,
                speed_mps=speeds[0],
                power_w=powers[0],
                cadence_rpm=p0.cadence_rpm,
                heart_rate_bpm=p0.heart_rate_bpm,
                altitude_m=p0.altitude_m,
                grade_pct=grades[0],
                distance_m=p0.distance_m,
                in_bounds=in_bounds,
            )

        if elapsed_s >= self.times[-1]:
            pl = self.points[-1]
            idx = len(self.points) - 1
            return TelemetrySample(
                elapsed_s=elapsed_s,
                timestamp=self.start_timestamp + elapsed_s,
                lat=pl.lat,
                lon=pl.lon,
                speed_mps=speeds[idx],
                power_w=powers[idx],
                cadence_rpm=pl.cadence_rpm,
                heart_rate_bpm=pl.heart_rate_bpm,
                altitude_m=pl.altitude_m,
                grade_pct=grades[idx],
                distance_m=pl.distance_m,
                in_bounds=in_bounds,
            )

        hi = bisect.bisect_right(self.times, elapsed_s)
        lo = max(0, hi - 1)
        hi = min(len(self.points) - 1, hi)

        t0 = self.times[lo]
        t1 = self.times[hi]
        alpha = 0.0 if t1 <= t0 else (elapsed_s - t0) / (t1 - t0)

        p0 = self.points[lo]
        p1 = self.points[hi]

        return TelemetrySample(
            elapsed_s=elapsed_s,
            timestamp=self.start_timestamp + elapsed_s,
            lat=_lerp_opt(p0.lat, p1.lat, alpha),
            lon=_lerp_opt(p0.lon, p1.lon, alpha),
            speed_mps=_lerp_opt(speeds[lo], speeds[hi], alpha),
            power_w=_lerp_opt(powers[lo], powers[hi], alpha),
            cadence_rpm=_lerp_opt(p0.cadence_rpm, p1.cadence_rpm, alpha),
            heart_rate_bpm=_lerp_opt(p0.heart_rate_bpm, p1.heart_rate_bpm, alpha),
            altitude_m=_lerp_opt(p0.altitude_m, p1.altitude_m, alpha),
            grade_pct=_lerp_opt(grades[lo], grades[hi], alpha),
            distance_m=_lerp_opt(p0.distance_m, p1.distance_m, alpha),
            in_bounds=True,
        )

    def sample_at_utc(
        self,
        utc_timestamp: float,
        offset_s: float = 0.0,
        smoothing: str = "instant",
    ) -> TelemetrySample:
        """Sample telemetry corresponding to a video UTC timestamp plus manual offset."""
        elapsed = (utc_timestamp + offset_s) - self.start_timestamp
        return self.sample_at(elapsed, smoothing=smoothing)

    def detect_highlights(self) -> List[HighlightMarker]:
        """Scan activity for peak watts, top speed, and steepest climb grade."""
        markers: List[HighlightMarker] = []

        # 1. Peak Power
        best_power: Optional[Tuple[int, float]] = None
        for idx, pt in enumerate(self.points):
            if pt.power_w is not None and math.isfinite(pt.power_w):
                if best_power is None or pt.power_w > best_power[1]:
                    best_power = (idx, pt.power_w)
        if best_power is not None and best_power[1] > 0:
            pt = self.points[best_power[0]]
            markers.append(
                HighlightMarker(
                    kind="peak_power",
                    elapsed_s=pt.elapsed_s,
                    timestamp=pt.timestamp,
                    value=best_power[1],
                    label=f"Peak Power {best_power[1]:.0f} W",
                    unit="W",
                )
            )

        # 2. Top Speed
        best_speed: Optional[Tuple[int, float]] = None
        for idx, pt in enumerate(self.points):
            if pt.speed_mps is not None and math.isfinite(pt.speed_mps):
                if best_speed is None or pt.speed_mps > best_speed[1]:
                    best_speed = (idx, pt.speed_mps)
        if best_speed is not None and best_speed[1] > 0.5:
            pt = self.points[best_speed[0]]
            kmh = best_speed[1] * 3.6
            markers.append(
                HighlightMarker(
                    kind="top_speed",
                    elapsed_s=pt.elapsed_s,
                    timestamp=pt.timestamp,
                    value=best_speed[1],
                    label=f"Top Speed {kmh:.1f} km/h",
                    unit="m/s",
                )
            )

        # 3. Steepest Grade (use 3s smoothed grade to reject single-sample GPS spikes)
        _, _, grades_3s = self._get_smoothed_arrays("3s")
        best_grade: Optional[Tuple[int, float]] = None
        for idx, g in enumerate(grades_3s):
            if g is not None and math.isfinite(g) and g > 1.0:
                if best_grade is None or g > best_grade[1]:
                    best_grade = (idx, g)
        if best_grade is not None:
            pt = self.points[best_grade[0]]
            markers.append(
                HighlightMarker(
                    kind="steepest_grade",
                    elapsed_s=pt.elapsed_s,
                    timestamp=pt.timestamp,
                    value=best_grade[1],
                    label=f"Steepest Grade {best_grade[1]:.1f}%",
                    unit="%",
                )
            )

        markers.sort(key=lambda m: m.elapsed_s)
        return markers

    def get_gps_track(self) -> List[Tuple[float, float]]:
        """Return ordered list of (lat, lon) coordinates."""
        return [
            (p.lat, p.lon)
            for p in self.points
            if p.lat is not None and p.lon is not None
        ]

    def get_elevation_profile(self) -> List[Tuple[float, float]]:
        """Return ordered list of (distance_m, altitude_m) pairs."""
        profile: List[Tuple[float, float]] = []
        for idx, p in enumerate(self.points):
            if p.altitude_m is None:
                continue
            dist = p.distance_m if p.distance_m is not None else float(idx)
            profile.append((dist, p.altitude_m))
        return profile


def _coerce_timestamp(raw_ts: object) -> Optional[float]:
    if raw_ts is None:
        return None
    if isinstance(raw_ts, datetime):
        dt = raw_ts if raw_ts.tzinfo is not None else raw_ts.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    if isinstance(raw_ts, (int, float)):
        return float(raw_ts)
    return None


def _coerce_float(value: object) -> Optional[float]:
    if value is None:
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _coerce_coord(value: object) -> Optional[float]:
    f = _coerce_float(value)
    if f is None:
        return None
    # garmin-fit-sdk returns semicircles as large integers; if already in degrees keep as-is.
    if abs(f) > 180.0:
        deg = f * SEMICIRCLES_TO_DEGREES
    else:
        deg = f
    if -180.0 <= deg <= 180.0:
        return deg
    return None


def parse_fit_file(path: str | Path) -> TelemetrySeries:
    """Decode a .fit file using garmin-fit-sdk into a normalized TelemetrySeries."""
    from garmin_fit_sdk import Decoder, Stream

    fit_path = Path(path)
    if not fit_path.is_file():
        raise FileNotFoundError(f"FIT file not found: {fit_path}")

    stream = Stream.from_file(str(fit_path))
    decoder = Decoder(stream)
    messages, errors = decoder.read(
        apply_scale_and_offset=True,
        convert_datetimes_to_dates=True,
        convert_types_to_strings=True,
        enable_crc_check=True,
        expand_sub_fields=True,
        expand_components=True,
        merge_heart_rates=True,
    )

    if errors:
        logger.warning("FIT decode reported %d warning(s) for %s: %s", len(errors), fit_path.name, errors[:3])

    records = messages.get("record_mesgs") or []
    if not records:
        raise ValueError(f"No telemetry record messages found in FIT file: {fit_path}")

    points: List[TelemetryPoint] = []
    cumulative_dist = 0.0
    prev_lat: Optional[float] = None
    prev_lon: Optional[float] = None

    for rec in records:
        ts = _coerce_timestamp(rec.get("timestamp"))
        if ts is None:
            continue

        lat = _coerce_coord(rec.get("position_lat"))
        lon = _coerce_coord(rec.get("position_long"))

        speed = _coerce_float(rec.get("enhanced_speed"))
        if speed is None:
            speed = _coerce_float(rec.get("speed"))

        altitude = _coerce_float(rec.get("enhanced_altitude"))
        if altitude is None:
            altitude = _coerce_float(rec.get("altitude"))

        power = _coerce_float(rec.get("power"))
        cadence = _coerce_float(rec.get("cadence"))
        hr = _coerce_float(rec.get("heart_rate"))
        grade = _coerce_float(rec.get("grade"))
        distance = _coerce_float(rec.get("distance"))

        if distance is None and lat is not None and lon is not None:
            if prev_lat is not None and prev_lon is not None:
                cumulative_dist += haversine_m(prev_lat, prev_lon, lat, lon)
            distance = cumulative_dist
        elif distance is not None:
            cumulative_dist = distance

        if lat is not None and lon is not None:
            prev_lat, prev_lon = lat, lon

        points.append(
            TelemetryPoint(
                elapsed_s=0.0,
                timestamp=ts,
                lat=lat,
                lon=lon,
                speed_mps=speed,
                power_w=power,
                cadence_rpm=cadence,
                heart_rate_bpm=hr,
                altitude_m=altitude,
                grade_pct=grade,
                distance_m=distance,
            )
        )

    if not points:
        raise ValueError(f"FIT file contains no timestamped telemetry points: {fit_path}")

    return TelemetrySeries(points=points, source_path=str(fit_path))
