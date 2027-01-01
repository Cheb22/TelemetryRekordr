"""QPainter anti-aliased RGBA telemetry overlay renderer with dynamic zones and privacy masking."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)

from app.fit_parser import TelemetrySample, TelemetrySeries, haversine_m
from app.gauge_layout import GaugeDescriptor, GaugeLayout

# Coggan 7-zone power model (% of FTP)
POWER_ZONES: Tuple[Tuple[float, int, str, str], ...] = (
    (0.55, 1, "Recovery", "#94a3b8"),
    (0.75, 2, "Endurance", "#38bdf8"),
    (0.90, 3, "Tempo", "#22c55e"),
    (1.05, 4, "Threshold", "#facc15"),
    (1.20, 5, "VO2 Max", "#fb923c"),
    (1.50, 6, "Anaerobic", "#ef4444"),
    (float("inf"), 7, "Sprint", "#d946ef"),
)

# 5-zone heart rate model (% of Max HR)
HR_ZONES: Tuple[Tuple[float, int, str, str], ...] = (
    (0.60, 1, "Z1 Warmup", "#94a3b8"),
    (0.70, 2, "Z2 Aerobic", "#38bdf8"),
    (0.80, 3, "Z3 Tempo", "#22c55e"),
    (0.90, 4, "Z4 Threshold", "#fb923c"),
    (float("inf"), 5, "Z5 Max", "#ef4444"),
)


def get_power_zone(power_w: Optional[float], ftp_watts: int) -> Tuple[int, str, str]:
    """Return (zone_number, zone_name, hex_color) for power relative to FTP."""
    if power_w is None or ftp_watts <= 0:
        return (0, "--", "#64748b")
    ratio = max(0.0, power_w) / float(ftp_watts)
    for upper, zone_num, name, color in POWER_ZONES:
        if ratio < upper:
            return (zone_num, name, color)
    return (7, "Sprint", "#d946ef")


def get_hr_zone(hr_bpm: Optional[float], max_hr: int) -> Tuple[int, str, str]:
    """Return (zone_number, zone_name, hex_color) for heart rate relative to Max HR."""
    if hr_bpm is None or max_hr <= 0:
        return (0, "--", "#64748b")
    ratio = max(0.0, hr_bpm) / float(max_hr)
    for upper, zone_num, name, color in HR_ZONES:
        if ratio < upper:
            return (zone_num, name, color)
    return (5, "Z5 Max", "#ef4444")


def apply_privacy_mask(
    track: Sequence[Tuple[float, float]],
    radius_m: float,
) -> List[Optional[Tuple[float, float]]]:
    """Mask route points within `radius_m` meters of start or end coordinates.

    Returns a list of same length as `track` where masked points are replaced by None.
    """
    if not track:
        return []
    if radius_m <= 0.0 or len(track) < 2:
        return list(track)

    start_lat, start_lon = track[0]
    end_lat, end_lon = track[-1]
    masked: List[Optional[Tuple[float, float]]] = []

    for lat, lon in track:
        d_start = haversine_m(lat, lon, start_lat, start_lon)
        d_end = haversine_m(lat, lon, end_lat, end_lon)
        if d_start <= radius_m or d_end <= radius_m:
            masked.append(None)
        else:
            masked.append((lat, lon))
    return masked


def is_in_privacy_zone(
    lat: Optional[float],
    lon: Optional[float],
    track: Sequence[Tuple[float, float]],
    radius_m: float,
) -> bool:
    """Return True if (lat, lon) lies inside the start or end privacy zone radius."""
    if lat is None or lon is None or radius_m <= 0.0 or len(track) < 2:
        return False
    start_lat, start_lon = track[0]
    end_lat, end_lon = track[-1]
    return (
        haversine_m(lat, lon, start_lat, start_lon) <= radius_m
        or haversine_m(lat, lon, end_lat, end_lon) <= radius_m
    )


def format_elapsed_time(seconds: float) -> str:
    sec = max(0, int(round(seconds)))
    h = sec // 3600
    m = (sec % 3600) // 60
    s = sec % 60
    if h > 0:
        return f"{h:d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def _project_track_normalized(
    masked_track: Sequence[Optional[Tuple[float, float]]],
) -> Tuple[List[Optional[Tuple[float, float]]], Optional[Tuple[float, float, float, float, float]]]:
    """Project (lat, lon) track into [0..1]x[0..1] aspect-corrected coordinates."""
    valid = [pt for pt in masked_track if pt is not None]
    if len(valid) < 2:
        return ([None for _ in masked_track], None)

    mean_lat = sum(pt[0] for pt in valid) / len(valid)
    cos_lat = max(0.05, math.cos(math.radians(mean_lat)))

    xs = [pt[1] * cos_lat for pt in valid]
    ys = [pt[0] for pt in valid]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)

    span = max(max_x - min_x, max_y - min_y, 1e-6)
    pad_x = (span - (max_x - min_x)) * 0.5
    pad_y = (span - (max_y - min_y)) * 0.5

    projected: List[Optional[Tuple[float, float]]] = []
    for pt in masked_track:
        if pt is None:
            projected.append(None)
        else:
            nx = ((pt[1] * cos_lat) - min_x + pad_x) / span
            ny = 1.0 - ((pt[0] - min_y + pad_y) / span)  # North up
            projected.append((nx, ny))

    meta = (cos_lat, min_x, min_y, pad_x, span)
    return projected, (cos_lat, min_x, min_y, pad_x, span)


class OverlayRenderer:
    """Thread-safe QPainter renderer producing crisp RGBA8888 telemetry overlays."""

    def __init__(
        self,
        layout: GaugeLayout,
        series: Optional[TelemetrySeries] = None,
    ) -> None:
        self.layout = layout
        self.series = series
        self._logo_cache: Dict[str, QImage] = {}
        self._scaled_logo_cache: Dict[Tuple[str, int, int], QImage] = {}

        # Precomputed route & elevation caches (invalidated when series or privacy changes)
        self._cached_privacy: float = -1.0
        self._raw_track: List[Tuple[float, float]] = []
        self._masked_track: List[Optional[Tuple[float, float]]] = []
        self._proj_track: List[Optional[Tuple[float, float]]] = []
        self._proj_meta: Optional[Tuple[float, float, float, float, float, float]] = None
        self._elev_profile: List[Tuple[float, float]] = []
        self._elev_bounds: Tuple[float, float, float, float] = (0.0, 1.0, 0.0, 1.0)
        # Reusable offscreen buffer & duplicate-frame cache for high-throughput 4K export
        self._reusable_img: Optional[QImage] = None
        self._last_render_key: Optional[tuple] = None
        self._last_render_bytes: Optional[bytes] = None
        self._rebuild_series_cache()

    def set_series(self, series: Optional[TelemetrySeries]) -> None:
        self.series = series
        self._last_render_key = None
        self._last_render_bytes = None
        self._rebuild_series_cache()

    def set_layout(self, layout: GaugeLayout) -> None:
        old_privacy = self._cached_privacy
        self.layout = layout
        self._last_render_key = None
        self._last_render_bytes = None
        if abs(old_privacy - layout.privacy_radius_m) > 1e-6:
            self._rebuild_privacy_projection()

    def _rebuild_series_cache(self) -> None:
        if self.series is None:
            self._raw_track = []
            self._masked_track = []
            self._proj_track = []
            self._proj_meta = None
            self._elev_profile = []
            self._elev_bounds = (0.0, 1.0, 0.0, 1.0)
            self._cached_privacy = self.layout.privacy_radius_m
            return

        # Downsample very long tracks gently for super-fast per-frame vector drawing (~600 pts max)
        raw_track = self.series.get_gps_track()
        self._raw_track = raw_track
        self._rebuild_privacy_projection()

        profile = self.series.get_elevation_profile()
        if len(profile) > 400:
            step = max(1, len(profile) // 400)
            profile = profile[::step] + [profile[-1]]
        self._elev_profile = profile
        if profile:
            d_min = profile[0][0]
            d_max = max(profile[-1][0], d_min + 1.0)
            a_min = min(p[1] for p in profile)
            a_max = max(p[1] for p in profile)
            if a_max - a_min < 10.0:
                mid = (a_min + a_max) * 0.5
                a_min, a_max = mid - 5.0, mid + 5.0
            self._elev_bounds = (d_min, d_max, a_min, a_max)
        else:
            self._elev_bounds = (0.0, 1.0, 0.0, 1.0)

    def _rebuild_privacy_projection(self) -> None:
        self._cached_privacy = self.layout.privacy_radius_m
        if not self._raw_track:
            self._masked_track = []
            self._proj_track = []
            self._proj_meta = None
            return

        masked = apply_privacy_mask(self._raw_track, self.layout.privacy_radius_m)
        if len(masked) > 600:
            step = max(1, len(masked) // 600)
            masked = masked[::step] + [masked[-1]]
        self._masked_track = masked

        valid = [pt for pt in masked if pt is not None]
        if len(valid) < 2:
            self._proj_track = []
            self._proj_meta = None
            return

        mean_lat = sum(pt[0] for pt in valid) / len(valid)
        cos_lat = max(0.05, math.cos(math.radians(mean_lat)))
        xs = [pt[1] * cos_lat for pt in valid]
        ys = [pt[0] for pt in valid]
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)
        span = max(max_x - min_x, max_y - min_y, 1e-6)
        pad_x = (span - (max_x - min_x)) * 0.5
        pad_y = (span - (max_y - min_y)) * 0.5

        proj: List[Optional[Tuple[float, float]]] = []
        for pt in masked:
            if pt is None:
                proj.append(None)
            else:
                nx = ((pt[1] * cos_lat) - min_x + pad_x) / span
                ny = 1.0 - ((pt[0] - min_y + pad_y) / span)
                proj.append((nx, ny))

        self._proj_track = proj
        self._proj_meta = (cos_lat, min_x, min_y, pad_x, pad_y, span)

    def _load_logo(self, path: Optional[str]) -> Optional[QImage]:
        if not path:
            return None
        cached = self._logo_cache.get(path)
        if cached is not None:
            return cached if not cached.isNull() else None
        p = Path(path)
        if not p.is_file():
            return None
        img = QImage(str(p))
        if img.isNull():
            return None
        img = img.convertToFormat(QImage.Format_RGBA8888)
        self._logo_cache[path] = img
        return img

    def render_frame(
        self,
        sample: Optional[TelemetrySample],
        width: int,
        height: int,
    ) -> QImage:
        """Render all visible gauges into a single transparent RGBA8888 QImage."""
        if abs(self._cached_privacy - self.layout.privacy_radius_m) > 1e-6:
            self._rebuild_privacy_projection()

        image = QImage(width, height, QImage.Format_RGBA8888)
        image.fill(Qt.transparent)

        painter = QPainter(image)
        try:
            painter.setRenderHint(QPainter.Antialiasing, True)
            painter.setRenderHint(QPainter.TextAntialiasing, True)
            painter.setRenderHint(QPainter.SmoothPixmapTransform, True)

            if self.layout.theme == "enduro_hud":
                self._draw_enduro_corner_ticks(painter, width, height)

            for gauge in self.layout.visible_gauges():
                gx, gy, gw, gh = gauge.pixel_rect(width, height)
                painter.save()
                painter.setOpacity(gauge.opacity)
                self._draw_gauge(painter, gauge, QRectF(gx, gy, gw, gh), sample)
                painter.restore()
        finally:
            painter.end()
        return image

    @staticmethod
    def _draw_enduro_corner_ticks(painter: QPainter, width: int, height: int) -> None:
        """Draw crisp white viewfinder L-brackets in all 4 corners for the Enduro Tactical HUD."""
        margin = max(12.0, min(width, height) * 0.022)
        arm = max(16.0, min(width, height) * 0.028)
        thick = max(2.0, min(width, height) * 0.0024)
        pen = QPen(QColor(255, 255, 255, 215), thick, Qt.SolidLine, Qt.SquareCap, Qt.MiterJoin)
        painter.save()
        painter.setPen(pen)
        # Top-left
        painter.drawLine(QPointF(margin, margin), QPointF(margin + arm, margin))
        painter.drawLine(QPointF(margin, margin), QPointF(margin, margin + arm))
        # Top-right
        painter.drawLine(QPointF(width - margin, margin), QPointF(width - margin - arm, margin))
        painter.drawLine(QPointF(width - margin, margin), QPointF(width - margin, margin + arm))
        # Bottom-left
        painter.drawLine(QPointF(margin, height - margin), QPointF(margin + arm, height - margin))
        painter.drawLine(QPointF(margin, height - margin), QPointF(margin, height - margin - arm))
        # Bottom-right
        painter.drawLine(QPointF(width - margin, height - margin), QPointF(width - margin - arm, height - margin))
        painter.drawLine(QPointF(width - margin, height - margin), QPointF(width - margin, height - margin - arm))
        painter.restore()

    def compute_overlay_bounds(
        self,
        width: int,
        height: int,
        intro_outro=None,
    ) -> Tuple[int, int, int, int]:
        """Return tight even-aligned (x, y, w, h) bounding box covering all visible gauges.

        Returns full frame when intro/outro logos are active so centered logos & scrims never clip.
        """
        if intro_outro is not None and intro_outro.has_logos():
            return (0, 0, width, height)

        visible = self.layout.visible_gauges()
        if not visible or self.layout.theme == "enduro_hud":
            return (0, 0, width, height)

        pad = max(12, int(round(min(width, height) * 0.015)))
        min_x = float(width)
        min_y = float(height)
        max_x = 0.0
        max_y = 0.0
        for g in visible:
            gx, gy, gw, gh = g.pixel_rect(width, height)
            min_x = min(min_x, gx)
            min_y = min(min_y, gy)
            max_x = max(max_x, gx + gw)
            max_y = max(max_y, gy + gh)

        x0 = max(0, int(math.floor(min_x)) - pad)
        y0 = max(0, int(math.floor(min_y)) - pad)
        x1 = min(width, int(math.ceil(max_x)) + pad)
        y1 = min(height, int(math.ceil(max_y)) + pad)

        # Even-align origin and dimensions for clean 4:2:0 / NV12 chroma compositing
        x0 = (x0 // 2) * 2
        y0 = (y0 // 2) * 2
        bw = max(2, min(width - x0, ((x1 - x0 + 1) // 2) * 2))
        bh = max(2, min(height - y0, ((y1 - y0 + 1) // 2) * 2))

        if bw * bh >= int(width * height * 0.85):
            return (0, 0, width, height)
        return (x0, y0, bw, bh)

    def _get_scaled_logo(self, path: Optional[str], max_w: int, max_h: int) -> Optional[QImage]:
        if not path or max_w < 2 or max_h < 2:
            return None
        key = (path, max_w, max_h)
        cached = self._scaled_logo_cache.get(key)
        if cached is not None:
            return cached if not cached.isNull() else None
        raw = self._load_logo(path)
        if raw is None or raw.isNull():
            return None
        scaled = raw.scaled(max_w, max_h, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self._scaled_logo_cache[key] = scaled
        return scaled

    def _draw_intro_outro_layer(
        self,
        painter: QPainter,
        full_width: int,
        full_height: int,
        intro_outro,
        in_alpha: float,
        out_alpha: float,
    ) -> None:
        """Render centered start or end brand/club logo with smooth alpha fade and dark scrim."""
        if in_alpha >= out_alpha and in_alpha > 0.005 and intro_outro.intro_logo_path:
            logo_path = intro_outro.intro_logo_path
            alpha = in_alpha
        elif out_alpha > 0.005 and intro_outro.outro_logo_path:
            logo_path = intro_outro.outro_logo_path
            alpha = out_alpha
        else:
            return

        max_h = max(24, int(round(full_height * intro_outro.logo_scale)))
        max_w = max(24, int(round(full_width * 0.65)))
        logo = self._get_scaled_logo(logo_path, max_w, max_h)
        if logo is None or logo.isNull():
            return

        painter.save()
        if intro_outro.logo_dim_bg > 0.01:
            scrim_a = int(round(255 * intro_outro.logo_dim_bg * alpha))
            painter.fillRect(0, 0, full_width, full_height, QColor(8, 12, 20, scrim_a))
        painter.setOpacity(alpha)
        dx = (full_width - logo.width()) * 0.5
        dy = (full_height - logo.height()) * 0.5
        painter.drawImage(QPointF(dx, dy), logo)
        painter.restore()

    def render_bumper_image(
        self,
        width: int,
        height: int,
        intro_outro,
        timeline_time_s: float,
        total_duration_s: float,
    ) -> Optional[QImage]:
        """Render standalone intro/outro logo bumper QImage for live PreviewCanvas display."""
        if intro_outro is None or not intro_outro.has_logos() or total_duration_s <= 0.2:
            return None
        in_a = intro_outro.intro_logo_alpha_at(timeline_time_s, total_duration_s)
        out_a = intro_outro.outro_logo_alpha_at(timeline_time_s, total_duration_s)
        if in_a <= 0.005 and out_a <= 0.005:
            return None
        img = QImage(width, height, QImage.Format_RGBA8888)
        img.fill(Qt.transparent)
        painter = QPainter(img)
        try:
            painter.setRenderHint(QPainter.Antialiasing, True)
            painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
            self._draw_intro_outro_layer(painter, width, height, intro_outro, in_a, out_a)
        finally:
            painter.end()
        return img

    @staticmethod
    def _sample_cache_key(sample: Optional[TelemetrySample]) -> tuple:
        """Quantize telemetry fields to rendered visual precision for duplicate-frame skipping."""
        if sample is None:
            return (None,)
        return (
            round(sample.speed_mps, 2) if sample.speed_mps is not None else None,
            round(sample.power_w, 0) if sample.power_w is not None else None,
            round(sample.cadence_rpm, 0) if sample.cadence_rpm is not None else None,
            round(sample.heart_rate_bpm, 0) if sample.heart_rate_bpm is not None else None,
            round(sample.altitude_m, 0) if sample.altitude_m is not None else None,
            round(sample.grade_pct, 1) if sample.grade_pct is not None else None,
            round(sample.distance_m, 0) if sample.distance_m is not None else None,
            int(round(sample.elapsed_s)),
            round(sample.lat, 5) if sample.lat is not None else None,
            round(sample.lon, 5) if sample.lon is not None else None,
        )

    def render_region_bytes(
        self,
        sample: Optional[TelemetrySample],
        full_width: int,
        full_height: int,
        region: Optional[Tuple[int, int, int, int]] = None,
        intro_outro=None,
        timeline_time_s: float = 0.0,
        total_duration_s: float = 0.0,
    ) -> bytes:
        """Render visible gauges (and optional intro/outro logos) inside `region` into RGBA bytes.

        Reuses one persistent QImage buffer and skips re-rendering when telemetry values
        and intro/outro fade alphas match the previous tick.
        """
        if abs(self._cached_privacy - self.layout.privacy_radius_m) > 1e-6:
            self._rebuild_privacy_projection()
            self._last_render_key = None

        hud_alpha = 1.0
        in_alpha = 0.0
        out_alpha = 0.0
        if intro_outro is not None and intro_outro.is_active() and total_duration_s > 0.2:
            hud_alpha = intro_outro.hud_alpha_at(timeline_time_s, total_duration_s)
            in_alpha = intro_outro.intro_logo_alpha_at(timeline_time_s, total_duration_s)
            out_alpha = intro_outro.outro_logo_alpha_at(timeline_time_s, total_duration_s)

        rx, ry, rw, rh = region if region is not None else (0, 0, full_width, full_height)
        cache_key = (
            full_width,
            full_height,
            rx,
            ry,
            rw,
            rh,
            round(hud_alpha, 2),
            round(in_alpha, 2),
            round(out_alpha, 2),
            self._sample_cache_key(sample),
        )
        if self._last_render_bytes is not None and self._last_render_key == cache_key:
            return self._last_render_bytes

        if (
            self._reusable_img is None
            or self._reusable_img.width() != rw
            or self._reusable_img.height() != rh
        ):
            self._reusable_img = QImage(rw, rh, QImage.Format_RGBA8888)

        img = self._reusable_img
        img.fill(Qt.transparent)

        painter = QPainter(img)
        try:
            painter.setRenderHint(QPainter.Antialiasing, True)
            painter.setRenderHint(QPainter.TextAntialiasing, True)
            painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
            if rx != 0 or ry != 0:
                painter.translate(-rx, -ry)

            if hud_alpha > 0.01:
                if self.layout.theme == "enduro_hud":
                    painter.save()
                    painter.setOpacity(hud_alpha)
                    self._draw_enduro_corner_ticks(painter, full_width, full_height)
                    painter.restore()

                for gauge in self.layout.visible_gauges():
                    gx, gy, gw, gh = gauge.pixel_rect(full_width, full_height)
                    painter.save()
                    painter.setOpacity(gauge.opacity * hud_alpha)
                    self._draw_gauge(painter, gauge, QRectF(gx, gy, gw, gh), sample)
                    painter.restore()

            if intro_outro is not None and (in_alpha > 0.005 or out_alpha > 0.005):
                self._draw_intro_outro_layer(
                    painter, full_width, full_height, intro_outro, in_alpha, out_alpha
                )
        finally:
            painter.end()

        expected_bpl = rw * 4
        bpl = img.bytesPerLine()
        buf = memoryview(img.constBits())
        if bpl == expected_bpl:
            raw = bytes(buf[: expected_bpl * rh])
        else:
            raw = b"".join(buf[row * bpl : row * bpl + expected_bpl] for row in range(rh))

        self._last_render_key = cache_key
        self._last_render_bytes = raw
        return raw

    def render_frame_bytes(
        self,
        sample: Optional[TelemetrySample],
        width: int,
        height: int,
    ) -> bytes:
        """Render full frame and return tightly packed raw RGBA bytes for FFmpeg stdin piping."""
        return self.render_region_bytes(sample, width, height, region=(0, 0, width, height))

    def render_single_gauge(
        self,
        gauge: GaugeDescriptor,
        sample: Optional[TelemetrySample],
        width: int,
        height: int,
    ) -> QImage:
        """Render one gauge into its own tight RGBA8888 QImage (for QGraphicsView items)."""
        if abs(self._cached_privacy - self.layout.privacy_radius_m) > 1e-6:
            self._rebuild_privacy_projection()

        w = max(32, int(width))
        h = max(24, int(height))
        image = QImage(w, h, QImage.Format_RGBA8888)
        image.fill(Qt.transparent)

        painter = QPainter(image)
        try:
            painter.setRenderHint(QPainter.Antialiasing, True)
            painter.setRenderHint(QPainter.TextAntialiasing, True)
            painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
            painter.setOpacity(gauge.opacity)
            self._draw_gauge(painter, gauge, QRectF(0, 0, w, h), sample)
        finally:
            painter.end()
        return image

    @staticmethod
    def _ui_font(size: int, bold: bool = True, letter_spacing: float = 0.0) -> QFont:
        """Create a crisp geometric sans font with Antigravity-style tracking."""
        font = QFont()
        font.setFamilies(["Inter", "Space Grotesk", "Segoe UI Variable Text", "Segoe UI", "Ubuntu"])
        font.setPointSize(max(6, int(size)))
        font.setWeight(QFont.DemiBold if bold else QFont.Medium)
        if letter_spacing > 0.0:
            font.setLetterSpacing(QFont.AbsoluteSpacing, letter_spacing)
        return font

    @staticmethod
    def _alpine_font(size: int, heavy: bool = True, letter_spacing: float = 0.4) -> QFont:
        """Create tall condensed bold display typography for the Alpine Descent HUD."""
        font = QFont()
        font.setFamilies([
            "Bahnschrift SemiCondensed",
            "DIN Condensed",
            "Barlow Condensed",
            "DejaVu Sans",
            "Segoe UI Variable Display",
            "Inter",
        ])
        font.setPointSize(max(6, int(size)))
        font.setWeight(QFont.Black if heavy else QFont.Bold)
        font.setStretch(QFont.SemiCondensed)
        if letter_spacing > 0.0:
            font.setLetterSpacing(QFont.AbsoluteSpacing, letter_spacing)
        return font

    @staticmethod
    def _draw_shadow_text(
        painter: QPainter,
        rect: QRectF,
        flags: int,
        text: str,
        color: QColor,
        shadow_alpha: int = 190,
    ) -> None:
        painter.setPen(QColor(0, 0, 0, shadow_alpha))
        painter.drawText(rect.translated(1.5, 1.8), flags, text)
        painter.setPen(color)
        painter.drawText(rect, flags, text)

    def _draw_alpine_metric_block(
        self,
        painter: QPainter,
        rect: QRectF,
        label_text: str,
        value_text: str,
    ) -> None:
        """Render a single tall condensed boxless Alpine Descent metric (label directly over giant numeral)."""
        pad_x = max(2.0, rect.width() * 0.04)
        lbl_h = rect.height() * 0.28
        lbl_size = max(7, int(min(rect.height() * 0.175, rect.width() * 0.18)))
        val_size = max(12, int(min(rect.height() * 0.56, rect.width() * 0.46)))

        lbl_rect = QRectF(rect.left() + pad_x, rect.top(), rect.width() - pad_x * 2, lbl_h)
        val_rect = QRectF(rect.left() + pad_x, rect.top() + lbl_h * 0.78, rect.width() - pad_x * 2, rect.height() - lbl_h * 0.78)

        painter.setFont(self._alpine_font(lbl_size, heavy=False, letter_spacing=1.0))
        self._draw_shadow_text(
            painter, lbl_rect, Qt.AlignLeft | Qt.AlignBottom, label_text.upper(), QColor(248, 250, 252, 232), shadow_alpha=155
        )
        painter.setFont(self._alpine_font(val_size, heavy=True, letter_spacing=0.6))
        self._draw_shadow_text(
            painter, val_rect, Qt.AlignLeft | Qt.AlignTop, value_text, QColor(255, 255, 255, 245), shadow_alpha=165
        )

    def _draw_radial_speed_dial(
        self,
        painter: QPainter,
        rect: QRectF,
        value_text: str,
        unit_text: str,
        ratio: float,
    ) -> None:
        """Render a circular broadcast radial speedometer dial (used by Crit Broadcast)."""
        side = min(rect.width(), rect.height())
        cx = rect.center().x()
        cy = rect.center().y()
        rad = max(16.0, side * 0.45)
        dial_rect = QRectF(cx - rad, cy - rad, rad * 2.0, rad * 2.0)

        # Subtle dark backdrop circle
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(8, 10, 14, 175))
        painter.drawEllipse(dial_rect)

        arc_w = max(4.0, side * 0.068)
        arc_rect = dial_rect.adjusted(arc_w * 0.9, arc_w * 0.9, -arc_w * 0.9, -arc_w * 0.9)
        start_deg = 225.0  # Bottom-left
        span_total = -270.0  # Clockwise sweep to bottom-right

        # Background arc track
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(QColor(255, 255, 255, 48), arc_w, Qt.SolidLine, Qt.RoundCap))
        painter.drawArc(arc_rect, int(start_deg * 16), int(span_total * 16))

        # Active orange-gold speed arc
        clamped = max(0.0, min(1.0, ratio))
        if clamped > 0.01:
            arc_grad = QLinearGradient(arc_rect.bottomLeft(), arc_rect.topRight())
            arc_grad.setColorAt(0.0, QColor("#e86520"))
            arc_grad.setColorAt(1.0, QColor("#cecf6e"))
            painter.setPen(QPen(QBrush(arc_grad), arc_w, Qt.SolidLine, Qt.RoundCap))
            painter.drawArc(arc_rect, int(start_deg * 16), int(span_total * clamped * 16))

        # Center speed number + gold unit label
        val_size = max(12, int(side * 0.25))
        painter.setFont(self._alpine_font(val_size, heavy=True, letter_spacing=0.4))
        val_rect = QRectF(cx - rad * 0.85, cy - rad * 0.45, rad * 1.7, rad * 0.72)
        self._draw_shadow_text(painter, val_rect, Qt.AlignCenter, value_text, QColor(255, 255, 255, 250), shadow_alpha=180)

        unit_size = max(7, int(side * 0.095))
        painter.setFont(self._ui_font(unit_size, bold=True, letter_spacing=1.2))
        unit_rect = QRectF(cx - rad * 0.7, cy + rad * 0.24, rad * 1.4, rad * 0.34)
        painter.setPen(QColor("#cecf6e"))
        painter.drawText(unit_rect, Qt.AlignCenter, unit_text)

    def _draw_card_bg(
        self,
        painter: QPainter,
        rect: QRectF,
        accent_hex: str = "#818cf8",
        draw_accent_bar: bool = True,
    ) -> None:
        theme = self.layout.theme
        if theme in ("pure_white", "stripped_back", "alpine_descent"):
            # Boxless minimal look: zero card background directly over transparent video
            return

        radius = min(rect.width(), rect.height()) * 0.16
        radius = max(6.0, min(14.0, radius))
        inner = rect.adjusted(1.0, 1.0, -1.0, -1.0)
        path = QPainterPath()

        if theme == "crit_broadcast":
            path.addRoundedRect(inner, 4.0, 4.0)
            painter.fillPath(path, QColor(6, 8, 12, 218))
            painter.setPen(QPen(QColor(255, 255, 255, 28), 1.0))
            painter.drawPath(path)
            return

        if theme == "enduro_hud":
            path.addRoundedRect(inner, 3.0, 3.0)
            painter.fillPath(path, QColor(8, 10, 12, 212))
            painter.setPen(QPen(QColor(255, 255, 255, 36), 1.0))
            painter.drawPath(path)
            if draw_accent_bar:
                bar_h = max(2.5, rect.height() * 0.045)
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor("#ff5a1f"))
                painter.drawRect(QRectF(inner.left(), inner.top(), inner.width(), bar_h))
            return

        if theme == "telemetry_strip":
            path.addRoundedRect(inner, 5.0, 5.0)
            painter.fillPath(path, QColor(9, 12, 20, 188))
            painter.setPen(QPen(QColor(148, 163, 255, 28), 1.0))
            painter.drawPath(path)
            if draw_accent_bar:
                bar_h = max(2.5, rect.height() * 0.045)
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor(accent_hex))
                painter.drawRect(QRectF(inner.left(), inner.bottom() - bar_h, inner.width(), bar_h))
            return

        if theme == "aero_neon":
            path.addRoundedRect(inner, radius, radius)
            painter.fillPath(path, QColor(6, 10, 18, 215))
            painter.setPen(QPen(QColor(accent_hex), 1.5))
            painter.drawPath(path)
            return

        # Default: antigravity (obsidian translucent glass card with indigo-cyan hairline glow)
        path.addRoundedRect(inner, radius, radius)
        grad = QLinearGradient(inner.topLeft(), inner.bottomRight())
        grad.setColorAt(0.0, QColor(14, 19, 34, 205))
        grad.setColorAt(0.55, QColor(9, 12, 22, 218))
        grad.setColorAt(1.0, QColor(6, 8, 16, 228))
        painter.fillPath(path, grad)

        # Subtle luminous glass border
        border_grad = QLinearGradient(inner.topLeft(), inner.bottomRight())
        border_grad.setColorAt(0.0, QColor(129, 140, 248, 90))
        border_grad.setColorAt(0.5, QColor(56, 189, 248, 45))
        border_grad.setColorAt(1.0, QColor(148, 163, 184, 30))
        painter.setPen(QPen(QBrush(border_grad), 1.0))
        painter.drawPath(path)

        if draw_accent_bar:
            bar_h = max(2.2, rect.height() * 0.042)
            bar_rect = QRectF(
                inner.left() + radius * 0.65,
                inner.top() + 1.8,
                max(10.0, inner.width() - radius * 1.3),
                bar_h,
            )
            bar_grad = QLinearGradient(bar_rect.topLeft(), bar_rect.topRight())
            base_col = QColor(accent_hex)
            bar_grad.setColorAt(0.0, QColor("#6366f1") if accent_hex == "#818cf8" else base_col)
            bar_grad.setColorAt(1.0, QColor("#22d3ee") if accent_hex in ("#818cf8", "#38bdf8", "#00b4d8") else base_col.lighter(120))
            painter.setPen(Qt.NoPen)
            painter.setBrush(bar_grad)
            painter.drawRoundedRect(bar_rect, bar_h * 0.5, bar_h * 0.5)

    def _draw_metric_card(
        self,
        painter: QPainter,
        rect: QRectF,
        title: str,
        value_text: str,
        unit_text: str,
        accent_hex: str = "#38bdf8",
        badge_text: Optional[str] = None,
        progress_ratio: Optional[float] = None,
    ) -> None:
        theme = self.layout.theme

        if theme == "alpine_descent":
            short_title = title.upper()
            if short_title == "POWER":
                short_title = "PWR"
            elif short_title == "GRADE":
                short_title = "GRAD."
            elif short_title == "HEART RATE":
                short_title = "BPM"
            elif short_title == "CADENCE":
                short_title = "RPM"
            self._draw_alpine_metric_block(painter, rect, short_title, value_text)
            return

        if theme == "crit_broadcast":
            self._draw_card_bg(painter, rect, accent_hex=accent_hex)
            pad_x = max(7.0, rect.width() * 0.065)
            pad_y = max(6.0, rect.height() * 0.08)
            # Thick luminous top meter bar
            bar_h = max(6.0, rect.height() * 0.21)
            bar_w = max(12.0, rect.width() - pad_x * 2)
            bar_rect = QRectF(rect.left() + pad_x, rect.top() + pad_y, bar_w, bar_h)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(255, 255, 255, 36))
            painter.drawRoundedRect(bar_rect, 2.0, 2.0)
            clamped = max(0.0, min(1.0, progress_ratio if progress_ratio is not None else 0.0))
            if clamped > 0.01:
                fill_col = QColor(accent_hex) if accent_hex not in ("#818cf8", "#38bdf8") else QColor("#e86520")
                painter.setBrush(fill_col)
                painter.drawRoundedRect(QRectF(bar_rect.left(), bar_rect.top(), bar_w * clamped, bar_h), 2.0, 2.0)
            # Bold white value bottom-left + gold/white unit & label right
            val_size = max(12, int(min(rect.height() * 0.44, rect.width() * 0.25)))
            painter.setFont(self._alpine_font(val_size, heavy=True, letter_spacing=0.4))
            val_rect = QRectF(rect.left() + pad_x, bar_rect.bottom() + 2.0, bar_w * 0.62, rect.bottom() - bar_rect.bottom() - pad_y)
            painter.setPen(QColor(255, 255, 255, 250))
            painter.drawText(val_rect, Qt.AlignLeft | Qt.AlignVCenter, value_text)

            unit_size = max(7, int(rect.height() * 0.16))
            painter.setFont(self._ui_font(unit_size, bold=True, letter_spacing=0.9))
            right_rect = QRectF(rect.left() + pad_x + bar_w * 0.50, bar_rect.bottom() + 2.0, bar_w * 0.50, rect.bottom() - bar_rect.bottom() - pad_y)
            lbl = unit_text or title.upper()
            painter.setPen(QColor("#cecf6e") if unit_text else QColor(220, 226, 236, 220))
            painter.drawText(right_rect, Qt.AlignRight | Qt.AlignVCenter, lbl)
            return

        boxless = theme in ("pure_white", "stripped_back")
        is_white = theme == "pure_white"
        is_stripped = theme == "stripped_back"
        is_aero = theme == "aero_neon"
        is_enduro = theme == "enduro_hud"

        self._draw_card_bg(painter, rect, accent_hex=accent_hex)

        pad_x = max(6.0, rect.width() * 0.075)
        pad_y = max(4.5, rect.height() * 0.085)

        # Wide-tracked uppercase micro-title
        title_font = self._ui_font(max(6, int(rect.height() * 0.135)), bold=True, letter_spacing=1.15)
        painter.setFont(title_font)
        title_rect = QRectF(
            rect.left() + pad_x,
            rect.top() + pad_y,
            rect.width() - pad_x * 2,
            rect.height() * 0.24,
        )
        title_color = QColor(255, 255, 255, 235) if is_white else (
            QColor(226, 232, 240, 210) if is_stripped else (
                QColor(255, 255, 255, 165) if is_enduro else QColor(165, 180, 212, 225)
            )
        )
        if boxless:
            self._draw_shadow_text(painter, title_rect, Qt.AlignLeft | Qt.AlignVCenter, title.upper(), title_color)
        else:
            painter.setPen(title_color)
            painter.drawText(title_rect, Qt.AlignLeft | Qt.AlignVCenter, title.upper())

        if badge_text and not is_stripped:
            badge_font = self._ui_font(max(6, int(rect.height() * 0.125)), bold=True, letter_spacing=0.6)
            painter.setFont(badge_font)
            b_col = QColor(255, 255, 255, 230) if is_white else (QColor("#ff5a1f") if is_enduro else QColor(accent_hex))
            if boxless:
                self._draw_shadow_text(painter, title_rect, Qt.AlignRight | Qt.AlignVCenter, badge_text, b_col)
            else:
                painter.setPen(b_col)
                painter.drawText(title_rect, Qt.AlignRight | Qt.AlignVCenter, badge_text)

        # Crisp geometric main value
        val_size = max(10, int(min(rect.height() * 0.43, rect.width() * 0.255)))
        val_font = self._alpine_font(val_size, heavy=True) if is_enduro else self._ui_font(val_size, bold=True)
        if not is_enduro:
            val_font.setWeight(QFont.Bold)
        painter.setFont(val_font)
        val_rect = QRectF(
            rect.left() + pad_x,
            rect.top() + rect.height() * 0.28,
            rect.width() - pad_x * 2,
            rect.height() * 0.50,
        )
        val_color = QColor(accent_hex) if is_aero else QColor(248, 250, 255, 255)
        if boxless:
            self._draw_shadow_text(painter, val_rect, Qt.AlignLeft | Qt.AlignVCenter, value_text, val_color, shadow_alpha=215)
        else:
            painter.setPen(val_color)
            painter.drawText(val_rect, Qt.AlignLeft | Qt.AlignVCenter, value_text)

        # Unit micro-label
        if unit_text:
            unit_font = self._ui_font(max(6, int(rect.height() * 0.14)), bold=True, letter_spacing=0.8)
            painter.setFont(unit_font)
            unit_rect = QRectF(
                rect.left() + pad_x,
                rect.top() + rect.height() * 0.60,
                rect.width() - pad_x * 2,
                rect.height() * 0.25,
            )
            u_col = QColor(255, 255, 255, 225) if is_white else (
                QColor(203, 213, 225, 215) if is_stripped else (
                    QColor("#ff5a1f") if is_enduro else QColor(accent_hex)
                )
            )
            if boxless:
                self._draw_shadow_text(painter, unit_rect, Qt.AlignRight | Qt.AlignVCenter, unit_text, u_col)
            else:
                painter.setPen(u_col)
                painter.drawText(unit_rect, Qt.AlignRight | Qt.AlignVCenter, unit_text)

        # Subtle thin white baseline rule for All-White Minimal; zone bar for glass cards; none for Stripped Back
        if is_white:
            line_y = rect.bottom() - max(3.0, rect.height() * 0.06)
            painter.setPen(QPen(QColor(0, 0, 0, 120), 2.2))
            painter.drawLine(QPointF(rect.left() + pad_x, line_y + 1), QPointF(rect.right() - pad_x, line_y + 1))
            painter.setPen(QPen(QColor(255, 255, 255, 195), 1.6))
            painter.drawLine(QPointF(rect.left() + pad_x, line_y), QPointF(rect.right() - pad_x, line_y))
        elif progress_ratio is not None and not is_stripped and theme != "telemetry_strip":
            bar_y = rect.bottom() - max(6.0, rect.height() * 0.10)
            bar_h = max(2.8, rect.height() * 0.045)
            full_w = rect.width() - pad_x * 2
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(148, 163, 255, 32))
            painter.drawRoundedRect(QRectF(rect.left() + pad_x, bar_y, full_w, bar_h), 2.0, 2.0)
            clamped = max(0.0, min(1.0, progress_ratio))
            if clamped > 0.01:
                fill_w = full_w * clamped
                bar_col = QColor("#ff5a1f") if is_enduro else QColor(accent_hex)
                p_grad = QLinearGradient(rect.left() + pad_x, bar_y, rect.left() + pad_x + fill_w, bar_y)
                p_grad.setColorAt(0.0, bar_col)
                p_grad.setColorAt(1.0, bar_col.lighter(125))
                painter.setBrush(p_grad)
                painter.drawRoundedRect(
                    QRectF(rect.left() + pad_x, bar_y, fill_w, bar_h), 2.0, 2.0
                )

    def _draw_gauge(
        self,
        painter: QPainter,
        gauge: GaugeDescriptor,
        rect: QRectF,
        sample: Optional[TelemetrySample],
    ) -> None:
        imperial = self.layout.units == "imperial"
        theme = self.layout.theme
        kind = gauge.kind

        if kind == "power":
            pwr = sample.power_w if sample else None
            z_num, z_name, z_col = get_power_zone(pwr, self.layout.ftp_watts)
            val = f"{pwr:.0f}" if pwr is not None else ("0" if theme == "alpine_descent" else "--")
            badge = f"Z{z_num}" if z_num > 0 else ""
            ratio = (pwr / (self.layout.ftp_watts * 1.5)) if pwr is not None else 0.0
            self._draw_metric_card(
                painter, rect, "Power", val, "W", accent_hex=z_col, badge_text=badge, progress_ratio=ratio
            )
        elif kind == "speed":
            spd = sample.speed_mps if sample else None
            if theme == "alpine_descent":
                # Signature stacked dual-unit Alpine Descent speedometer (MPH over KMH)
                mph_txt = f"{spd * 2.23693629:.0f}" if spd is not None else "--"
                kmh_txt = f"{spd * 3.6:.0f}" if spd is not None else "--"
                half_h = rect.height() * 0.49
                top_r = QRectF(rect.left(), rect.top(), rect.width(), half_h)
                bot_r = QRectF(rect.left(), rect.top() + half_h + rect.height() * 0.02, rect.width(), half_h)
                self._draw_alpine_metric_block(painter, top_r, "MPH", mph_txt)
                self._draw_alpine_metric_block(painter, bot_r, "KMH", kmh_txt)
                return
            if spd is not None:
                conv = spd * 2.23693629 if imperial else spd * 3.6
                val = f"{conv:.0f}" if theme == "crit_broadcast" else f"{conv:.1f}"
                ratio = conv / (45.0 if imperial else 72.0)
            else:
                val = "--"
                ratio = 0.0
            unit = "MPH" if imperial else "KM/H"
            if theme == "crit_broadcast":
                self._draw_radial_speed_dial(painter, rect, val, unit, ratio)
            else:
                self._draw_metric_card(
                    painter, rect, "Speed", val, unit, accent_hex="#38bdf8", progress_ratio=ratio
                )
        elif kind == "heart_rate":
            hr = sample.heart_rate_bpm if sample else None
            z_num, _, z_col = get_hr_zone(hr, self.layout.max_hr)
            val = f"{hr:.0f}" if hr is not None else "--"
            badge = f"Z{z_num}" if z_num > 0 else ""
            ratio = (hr / float(self.layout.max_hr)) if hr is not None else 0.0
            self._draw_metric_card(
                painter, rect, "Heart Rate", val, "BPM", accent_hex=z_col, badge_text=badge, progress_ratio=ratio
            )
        elif kind == "cadence":
            cad = sample.cadence_rpm if sample else None
            val = f"{cad:.0f}" if cad is not None else "--"
            ratio = (cad / 120.0) if cad is not None else 0.0
            self._draw_metric_card(
                painter, rect, "Cadence", val, "RPM", accent_hex="#a78bfa", progress_ratio=ratio
            )
        elif kind == "grade":
            grd = sample.grade_pct if sample else None
            if grd is not None:
                if theme == "alpine_descent":
                    val = f"{int(round(grd)):d}"
                else:
                    val = f"{grd:+.1f}"
                col = "#ef4444" if grd >= 8.0 else ("#fb923c" if grd >= 4.0 else ("#38bdf8" if grd <= -3.0 else "#34d399"))
            else:
                val = "--"
                col = "#64748b"
            self._draw_metric_card(painter, rect, "Grade", val, "%", accent_hex=col)
        elif kind == "altitude":
            alt = sample.altitude_m if sample else None
            if alt is not None:
                conv = alt * 3.28084 if imperial else alt
                val = f"{conv:.0f}"
            else:
                val = "--"
            unit = "FT" if imperial else "M"
            self._draw_metric_card(painter, rect, "Altitude", val, unit, accent_hex="#34d399")
        elif kind == "distance":
            dist = sample.distance_m if sample else None
            if dist is not None:
                conv = (dist / 1609.344) if imperial else (dist / 1000.0)
                val = f"{conv:.2f}"
            else:
                val = "--"
            unit = "MI" if imperial else "KM"
            self._draw_metric_card(painter, rect, "Distance", val, unit, accent_hex="#818cf8")
        elif kind == "elapsed_time":
            val = format_elapsed_time(sample.elapsed_s) if sample else "00:00"
            self._draw_metric_card(painter, rect, "Time", val, "", accent_hex="#c7d2fe")
        elif kind == "route_map":
            self._draw_route_map(painter, rect, sample)
        elif kind == "elevation_profile":
            self._draw_elevation_profile(painter, rect, sample)
        elif kind == "custom_logo":
            self._draw_custom_logo(painter, gauge, rect)

    def _draw_route_map(
        self,
        painter: QPainter,
        rect: QRectF,
        sample: Optional[TelemetrySample],
    ) -> None:
        theme = self.layout.theme
        boxless = theme in ("pure_white", "stripped_back", "alpine_descent", "crit_broadcast")
        is_white = theme in ("pure_white", "alpine_descent")
        is_alpine = theme == "alpine_descent"
        is_crit = theme == "crit_broadcast"

        if not is_crit:
            self._draw_card_bg(painter, rect, accent_hex="#ff5a1f" if theme == "enduro_hud" else "#818cf8")
        pad = max(6.0, min(rect.width(), rect.height()) * (0.06 if is_alpine else 0.09))
        title_h = 0.0 if theme in ("stripped_back", "alpine_descent", "crit_broadcast") else max(12.0, rect.height() * 0.12)

        if title_h > 0:
            title_font = self._ui_font(max(6, int(rect.height() * 0.072)), bold=True, letter_spacing=1.15)
            painter.setFont(title_font)
            label = "ROUTE" + (" (PRIVACY)" if self.layout.privacy_radius_m > 0 else "")
            t_rect = QRectF(rect.left() + pad, rect.top() + 5.0, rect.width() - pad * 2, title_h)
            if boxless:
                self._draw_shadow_text(painter, t_rect, Qt.AlignLeft | Qt.AlignVCenter, label, QColor(255, 255, 255, 235))
            else:
                painter.setPen(QColor(165, 180, 212, 225))
                painter.drawText(t_rect, Qt.AlignLeft | Qt.AlignVCenter, label)

        plot = QRectF(
            rect.left() + pad,
            rect.top() + title_h + (2.0 if is_alpine else 5.0),
            max(10.0, rect.width() - pad * 2),
            max(10.0, rect.height() - title_h - pad - (2.0 if is_alpine else 5.0)),
        )

        if not self._proj_track or self._proj_meta is None:
            painter.setPen(QColor(226, 232, 240, 190) if boxless else QColor(148, 163, 184, 180))
            painter.drawText(plot, Qt.AlignCenter, "No GPS Track")
            return

        # Draw visible segments (skipping None gaps created by privacy zone masking)
        route_path = QPainterPath()
        in_subpath = False
        for pt in self._proj_track:
            if pt is None:
                in_subpath = False
                continue
            px = plot.left() + pt[0] * plot.width()
            py = plot.top() + pt[1] * plot.height()
            if not in_subpath:
                route_path.moveTo(px, py)
                in_subpath = True
            else:
                route_path.lineTo(px, py)

        line_w = max(2.0, min(plot.width(), plot.height()) * (0.019 if is_alpine else 0.024))
        painter.setBrush(Qt.NoBrush)
        if boxless:
            # Drop shadow behind crisp white boxless route outline
            painter.save()
            painter.translate(1.4, 1.4)
            painter.setPen(QPen(QColor(0, 0, 0, 145), line_w + 1.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.drawPath(route_path)
            painter.restore()
            painter.setPen(QPen(QColor(255, 255, 255, 238), line_w, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        elif theme == "enduro_hud":
            painter.setPen(QPen(QColor(244, 246, 247, 210), line_w, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        elif theme == "antigravity":
            route_grad = QLinearGradient(plot.topLeft(), plot.bottomRight())
            route_grad.setColorAt(0.0, QColor(129, 140, 248, 210))
            route_grad.setColorAt(1.0, QColor(56, 189, 248, 210))
            painter.setPen(QPen(QBrush(route_grad), line_w, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        else:
            stroke = QColor("#38bdf8") if theme == "aero_neon" else QColor(148, 163, 184, 185)
            painter.setPen(QPen(stroke, line_w, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.drawPath(route_path)

        # Draw glowing live position marker if outside privacy zone
        if sample and sample.lat is not None and sample.lon is not None:
            if not is_in_privacy_zone(sample.lat, sample.lon, self._raw_track, self.layout.privacy_radius_m):
                cos_lat, min_x, min_y, pad_x, pad_y, span = self._proj_meta
                nx = ((sample.lon * cos_lat) - min_x + pad_x) / span
                ny = 1.0 - ((sample.lat - min_y + pad_y) / span)
                if -0.05 <= nx <= 1.05 and -0.05 <= ny <= 1.05:
                    cx = plot.left() + max(0.0, min(1.0, nx)) * plot.width()
                    cy = plot.top() + max(0.0, min(1.0, ny)) * plot.height()
                    r = max(4.2, line_w * (2.4 if is_alpine else 2.1))
                    if is_white:
                        painter.setPen(QPen(QColor(0, 0, 0, 170), 1.6))
                        painter.setBrush(QColor(255, 255, 255, 255))
                        painter.drawEllipse(QPointF(cx, cy), r, r)
                    elif is_crit or theme == "enduro_hud":
                        painter.setPen(QPen(QColor(255, 255, 255, 240), 1.6))
                        painter.setBrush(QColor("#ff5a1f"))
                        painter.drawEllipse(QPointF(cx, cy), r * 1.15, r * 1.15)
                    else:
                        painter.setPen(Qt.NoPen)
                        painter.setBrush(QColor(99, 102, 241, 85))
                        painter.drawEllipse(QPointF(cx, cy), r * 2.1, r * 2.1)
                        painter.setBrush(QColor("#22d3ee"))
                        painter.setPen(QPen(QColor(255, 255, 255, 245), 1.5))
                        painter.drawEllipse(QPointF(cx, cy), r, r)

    def _draw_elevation_profile(
        self,
        painter: QPainter,
        rect: QRectF,
        sample: Optional[TelemetrySample],
    ) -> None:
        theme = self.layout.theme
        is_alpine = theme == "alpine_descent"
        boxless = theme in ("pure_white", "stripped_back", "alpine_descent")
        is_white = theme in ("pure_white", "alpine_descent")

        self._draw_card_bg(painter, rect, accent_hex="#ff5a1f" if theme == "enduro_hud" else "#38bdf8")

        if is_alpine:
            # Signature Alpine Descent bottom-left elevation slope:
            # Titleless translucent white profile + dual-unit altitude callout (M / FT) above the curve
            top_pad = max(14.0, rect.height() * 0.22)
            plot = QRectF(
                rect.left(),
                rect.top() + top_pad,
                max(10.0, rect.width()),
                max(10.0, rect.height() - top_pad),
            )
            if sample and sample.altitude_m is not None:
                alt_m = sample.altitude_m
                alt_ft = alt_m * 3.28084
                alt_size = max(7, int(rect.height() * 0.088))
                painter.setFont(self._alpine_font(alt_size, heavy=False, letter_spacing=0.7))
                callout_x = rect.left() + max(8.0, rect.width() * 0.045)
                callout_rect = QRectF(callout_x, rect.top() + 2.0, rect.width() * 0.55, top_pad + 10.0)
                self._draw_shadow_text(
                    painter,
                    callout_rect,
                    Qt.AlignLeft | Qt.AlignTop,
                    f"{alt_m:.0f} M\n{alt_ft:.0f} FT",
                    QColor(255, 255, 255, 232),
                    shadow_alpha=155,
                )
        else:
            pad = max(8.0, rect.width() * 0.04)
            title_h = max(12.0, rect.height() * 0.20)
            title_font = self._ui_font(max(6, int(rect.height() * 0.105)), bold=True, letter_spacing=1.15)
            painter.setFont(title_font)

            imperial = self.layout.units == "imperial"
            header_right = ""
            if sample and sample.altitude_m is not None:
                alt_val = sample.altitude_m * 3.28084 if imperial else sample.altitude_m
                unit = "ft" if imperial else "m"
                grade_str = f"  {sample.grade_pct:+.1f}%" if sample.grade_pct is not None else ""
                header_right = f"{alt_val:.0f}{unit}{grade_str}"

            header_rect = QRectF(rect.left() + pad, rect.top() + 4.0, rect.width() - pad * 2, title_h)
            if boxless:
                self._draw_shadow_text(painter, header_rect, Qt.AlignLeft | Qt.AlignVCenter, "ELEVATION", QColor(255, 255, 255, 230))
                if header_right:
                    self._draw_shadow_text(painter, header_rect, Qt.AlignRight | Qt.AlignVCenter, header_right, QColor(255, 255, 255, 245))
            else:
                painter.setPen(QColor(165, 180, 212, 225))
                painter.drawText(header_rect, Qt.AlignLeft | Qt.AlignVCenter, "ELEVATION")
                if header_right:
                    painter.setPen(QColor("#ff5a1f") if theme == "enduro_hud" else QColor("#38bdf8"))
                    painter.drawText(header_rect, Qt.AlignRight | Qt.AlignVCenter, header_right)

            plot = QRectF(
                rect.left() + pad,
                rect.top() + title_h + 5.0,
                max(10.0, rect.width() - pad * 2),
                max(10.0, rect.height() - title_h - pad - 4.0),
            )

        if len(self._elev_profile) < 2:
            if not is_alpine:
                painter.setPen(QColor(226, 232, 240, 185) if boxless else QColor(148, 163, 184, 180))
                painter.drawText(plot, Qt.AlignCenter, "No Elevation Data")
            return

        d_min, d_max, a_min, a_max = self._elev_bounds
        d_span = max(d_max - d_min, 1e-6)
        a_span = max(a_max - a_min, 1e-6)

        line_path = QPainterPath()
        fill_path = QPainterPath()

        first_d, first_a = self._elev_profile[0]
        x0 = plot.left() + ((first_d - d_min) / d_span) * plot.width()
        y0 = plot.bottom() - ((first_a - a_min) / a_span) * plot.height()
        line_path.moveTo(x0, y0)
        fill_path.moveTo(x0, plot.bottom())
        fill_path.lineTo(x0, y0)

        last_x = x0
        for d, a in self._elev_profile[1:]:
            px = plot.left() + ((d - d_min) / d_span) * plot.width()
            py = plot.bottom() - ((a - a_min) / a_span) * plot.height()
            line_path.lineTo(px, py)
            fill_path.lineTo(px, py)
            last_x = px

        fill_path.lineTo(last_x, plot.bottom())
        fill_path.closeSubpath()

        fill_grad = QLinearGradient(plot.topLeft(), plot.bottomLeft())
        if is_alpine:
            fill_grad.setColorAt(0.0, QColor(255, 255, 255, 92))
            fill_grad.setColorAt(1.0, QColor(255, 255, 255, 32))
            stroke_pen = QPen(QColor(255, 255, 255, 245), max(2.2, rect.height() * 0.016))
        elif boxless:
            fill_grad.setColorAt(0.0, QColor(255, 255, 255, 75))
            fill_grad.setColorAt(1.0, QColor(255, 255, 255, 8))
            stroke_pen = QPen(QColor(255, 255, 255, 235), max(1.8, rect.height() * 0.02))
        elif theme == "enduro_hud":
            fill_grad.setColorAt(0.0, QColor(255, 90, 31, 105))
            fill_grad.setColorAt(1.0, QColor(255, 90, 31, 12))
            stroke_pen = QPen(QColor("#ff5a1f"), max(1.8, rect.height() * 0.02))
        else:
            fill_grad.setColorAt(0.0, QColor(99, 102, 241, 115))
            fill_grad.setColorAt(0.55, QColor(56, 189, 248, 55))
            fill_grad.setColorAt(1.0, QColor(34, 211, 238, 8))
            stroke_grad = QLinearGradient(plot.topLeft(), plot.topRight())
            stroke_grad.setColorAt(0.0, QColor("#818cf8"))
            stroke_grad.setColorAt(1.0, QColor("#22d3ee"))
            stroke_pen = QPen(QBrush(stroke_grad), max(1.8, rect.height() * 0.02))

        painter.fillPath(fill_path, fill_grad)
        painter.setBrush(Qt.NoBrush)
        painter.setPen(stroke_pen)
        painter.drawPath(line_path)

        # Current climb cursor
        if sample and sample.distance_m is not None:
            nx = max(0.0, min(1.0, (sample.distance_m - d_min) / d_span))
            cx = plot.left() + nx * plot.width()
            if not is_alpine:
                painter.setPen(QPen(QColor(255, 255, 255, 175), 1.2, Qt.DashLine))
                painter.drawLine(QPointF(cx, plot.top()), QPointF(cx, plot.bottom()))

            if sample.altitude_m is not None:
                ny = max(0.0, min(1.0, (sample.altitude_m - a_min) / a_span))
                cy = plot.bottom() - ny * plot.height()
                r = max(3.8, rect.height() * (0.032 if is_alpine else 0.042))
                painter.setBrush(QColor("#ffffff") if is_white else QColor("#facc15"))
                painter.setPen(QPen(QColor(15, 23, 42, 210), 1.5))
                painter.drawEllipse(QPointF(cx, cy), r, r)

    def _draw_custom_logo(
        self,
        painter: QPainter,
        gauge: GaugeDescriptor,
        rect: QRectF,
    ) -> None:
        logo_img = self._load_logo(gauge.custom_image_path)
        if logo_img is None:
            self._draw_card_bg(painter, rect, accent_hex="#94a3b8", draw_accent_bar=False)
            font = QFont("Segoe UI", max(8, int(rect.height() * 0.20)))
            painter.setFont(font)
            painter.setPen(QColor(148, 163, 184, 210))
            painter.drawText(rect, Qt.AlignCenter, "LOGO")
            return

        scaled = logo_img.scaled(
            int(rect.width()),
            int(rect.height()),
            Qt.KeepAspectRatio,
            Qt.SmoothTransformation,
        )
        dx = rect.left() + (rect.width() - scaled.width()) * 0.5
        dy = rect.top() + (rect.height() - scaled.height()) * 0.5
        painter.drawImage(QPointF(dx, dy), scaled)
