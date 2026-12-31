"""QPainter anti-aliased RGBA telemetry overlay renderer with dynamic zones and privacy masking."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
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

        # Precomputed route & elevation caches (invalidated when series or privacy changes)
        self._cached_privacy: float = -1.0
        self._raw_track: List[Tuple[float, float]] = []
        self._masked_track: List[Optional[Tuple[float, float]]] = []
        self._proj_track: List[Optional[Tuple[float, float]]] = []
        self._proj_meta: Optional[Tuple[float, float, float, float, float, float]] = None
        self._elev_profile: List[Tuple[float, float]] = []
        self._elev_bounds: Tuple[float, float, float, float] = (0.0, 1.0, 0.0, 1.0)
        self._rebuild_series_cache()

    def set_series(self, series: Optional[TelemetrySeries]) -> None:
        self.series = series
        self._rebuild_series_cache()

    def set_layout(self, layout: GaugeLayout) -> None:
        old_privacy = self._cached_privacy
        self.layout = layout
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
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.TextAntialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)

        for gauge in self.layout.visible_gauges():
            gx, gy, gw, gh = gauge.pixel_rect(width, height)
            painter.save()
            painter.setOpacity(gauge.opacity)
            self._draw_gauge(painter, gauge, QRectF(gx, gy, gw, gh), sample)
            painter.restore()

        painter.end()
        return image

    def render_frame_bytes(
        self,
        sample: Optional[TelemetrySample],
        width: int,
        height: int,
    ) -> bytes:
        """Render frame and return tightly packed raw RGBA bytes for FFmpeg stdin piping."""
        img = self.render_frame(sample, width, height)
        expected_bpl = width * 4
        bpl = img.bytesPerLine()
        buf = memoryview(img.constBits())
        if bpl == expected_bpl:
            return bytes(buf[: expected_bpl * height])
        # Strip row padding if Qt aligned scanlines
        chunks = [
            buf[row * bpl : row * bpl + expected_bpl] for row in range(height)
        ]
        return b"".join(chunks)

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
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.TextAntialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        painter.setOpacity(gauge.opacity)
        self._draw_gauge(painter, gauge, QRectF(0, 0, w, h), sample)
        painter.end()
        return image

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

    def _draw_card_bg(
        self,
        painter: QPainter,
        rect: QRectF,
        accent_hex: str = "#00b4d8",
        draw_accent_bar: bool = True,
    ) -> None:
        theme = self.layout.theme
        if theme in ("virb_white", "stripped_back"):
            # Boxless VIRB look: zero card background directly over transparent video
            return

        radius = min(rect.width(), rect.height()) * 0.14
        radius = max(5.0, min(14.0, radius))
        inner = rect.adjusted(1.0, 1.0, -1.0, -1.0)
        path = QPainterPath()

        if theme == "virb_bar":
            path.addRoundedRect(inner, 4.0, 4.0)
            painter.fillPath(path, QColor(10, 12, 16, 175))
            if draw_accent_bar:
                bar_h = max(2.5, rect.height() * 0.045)
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor(accent_hex))
                painter.drawRect(QRectF(inner.left(), inner.bottom() - bar_h, inner.width(), bar_h))
            return

        if theme == "aero_neon":
            path.addRoundedRect(inner, radius, radius)
            painter.fillPath(path, QColor(6, 10, 16, 210))
            painter.setPen(QPen(QColor(accent_hex), 1.5))
            painter.drawPath(path)
            return

        # Default: studio_dark (compact dark glass card)
        path.addRoundedRect(inner, radius, radius)
        grad = QLinearGradient(inner.topLeft(), inner.bottomLeft())
        grad.setColorAt(0.0, QColor(18, 22, 30, 195))
        grad.setColorAt(1.0, QColor(10, 13, 18, 215))
        painter.fillPath(path, grad)

        painter.setPen(QPen(QColor(255, 255, 255, 34), 1.0))
        painter.drawPath(path)

        if draw_accent_bar:
            bar_h = max(2.5, rect.height() * 0.05)
            bar_rect = QRectF(
                inner.left() + radius * 0.6,
                inner.top() + 2.0,
                max(8.0, inner.width() - radius * 1.2),
                bar_h,
            )
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(accent_hex))
            painter.drawRoundedRect(bar_rect, bar_h * 0.5, bar_h * 0.5)

    def _draw_metric_card(
        self,
        painter: QPainter,
        rect: QRectF,
        title: str,
        value_text: str,
        unit_text: str,
        accent_hex: str = "#00b4d8",
        badge_text: Optional[str] = None,
        progress_ratio: Optional[float] = None,
    ) -> None:
        theme = self.layout.theme
        boxless = theme in ("virb_white", "stripped_back")
        is_white = theme == "virb_white"
        is_stripped = theme == "stripped_back"
        is_aero = theme == "aero_neon"

        self._draw_card_bg(painter, rect, accent_hex=accent_hex)

        pad_x = max(5.0, rect.width() * 0.07)
        pad_y = max(4.0, rect.height() * 0.08)

        # Title row
        title_font = QFont("Segoe UI", max(6, int(rect.height() * 0.145)))
        title_font.setBold(True)
        painter.setFont(title_font)
        title_rect = QRectF(
            rect.left() + pad_x,
            rect.top() + pad_y,
            rect.width() - pad_x * 2,
            rect.height() * 0.24,
        )
        title_color = QColor(255, 255, 255, 235) if is_white else (
            QColor(226, 232, 240, 210) if is_stripped else QColor(186, 198, 214, 225)
        )
        if boxless:
            self._draw_shadow_text(painter, title_rect, Qt.AlignLeft | Qt.AlignVCenter, title.upper(), title_color)
        else:
            painter.setPen(title_color)
            painter.drawText(title_rect, Qt.AlignLeft | Qt.AlignVCenter, title.upper())

        if badge_text and not is_stripped:
            badge_font = QFont("Segoe UI", max(6, int(rect.height() * 0.13)))
            badge_font.setBold(True)
            painter.setFont(badge_font)
            b_col = QColor(255, 255, 255, 230) if is_white else QColor(accent_hex)
            if boxless:
                self._draw_shadow_text(painter, title_rect, Qt.AlignRight | Qt.AlignVCenter, badge_text, b_col)
            else:
                painter.setPen(b_col)
                painter.drawText(title_rect, Qt.AlignRight | Qt.AlignVCenter, badge_text)

        # Main value
        val_size = max(10, int(min(rect.height() * 0.44, rect.width() * 0.26)))
        val_font = QFont("Segoe UI", val_size)
        val_font.setBold(True)
        painter.setFont(val_font)
        val_rect = QRectF(
            rect.left() + pad_x,
            rect.top() + rect.height() * 0.28,
            rect.width() - pad_x * 2,
            rect.height() * 0.50,
        )
        val_color = QColor(accent_hex) if is_aero else QColor(255, 255, 255, 255)
        if boxless:
            self._draw_shadow_text(painter, val_rect, Qt.AlignLeft | Qt.AlignVCenter, value_text, val_color, shadow_alpha=215)
        else:
            painter.setPen(val_color)
            painter.drawText(val_rect, Qt.AlignLeft | Qt.AlignVCenter, value_text)

        # Unit label
        if unit_text:
            unit_font = QFont("Segoe UI", max(6, int(rect.height() * 0.15)))
            unit_font.setBold(True)
            painter.setFont(unit_font)
            unit_rect = QRectF(
                rect.left() + pad_x,
                rect.top() + rect.height() * 0.60,
                rect.width() - pad_x * 2,
                rect.height() * 0.25,
            )
            u_col = QColor(255, 255, 255, 225) if is_white else (
                QColor(203, 213, 225, 215) if is_stripped else QColor(accent_hex)
            )
            if boxless:
                self._draw_shadow_text(painter, unit_rect, Qt.AlignRight | Qt.AlignVCenter, unit_text, u_col)
            else:
                painter.setPen(u_col)
                painter.drawText(unit_rect, Qt.AlignRight | Qt.AlignVCenter, unit_text)

        # Subtle thin white baseline rule for VIRB All-White; zone bar for dark cards; none for Stripped Back
        if is_white:
            line_y = rect.bottom() - max(3.0, rect.height() * 0.06)
            painter.setPen(QPen(QColor(0, 0, 0, 120), 2.2))
            painter.drawLine(QPointF(rect.left() + pad_x, line_y + 1), QPointF(rect.right() - pad_x, line_y + 1))
            painter.setPen(QPen(QColor(255, 255, 255, 195), 1.6))
            painter.drawLine(QPointF(rect.left() + pad_x, line_y), QPointF(rect.right() - pad_x, line_y))
        elif progress_ratio is not None and not is_stripped and theme != "virb_bar":
            bar_y = rect.bottom() - max(6.0, rect.height() * 0.10)
            bar_h = max(3.0, rect.height() * 0.05)
            full_w = rect.width() - pad_x * 2
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(255, 255, 255, 32))
            painter.drawRoundedRect(QRectF(rect.left() + pad_x, bar_y, full_w, bar_h), 2.0, 2.0)
            clamped = max(0.0, min(1.0, progress_ratio))
            if clamped > 0.01:
                painter.setBrush(QColor(accent_hex))
                painter.drawRoundedRect(
                    QRectF(rect.left() + pad_x, bar_y, full_w * clamped, bar_h), 2.0, 2.0
                )

    def _draw_gauge(
        self,
        painter: QPainter,
        gauge: GaugeDescriptor,
        rect: QRectF,
        sample: Optional[TelemetrySample],
    ) -> None:
        imperial = self.layout.units == "imperial"
        kind = gauge.kind

        if kind == "power":
            pwr = sample.power_w if sample else None
            z_num, z_name, z_col = get_power_zone(pwr, self.layout.ftp_watts)
            val = f"{pwr:.0f}" if pwr is not None else "--"
            badge = f"Z{z_num}" if z_num > 0 else ""
            ratio = (pwr / (self.layout.ftp_watts * 1.5)) if pwr is not None else 0.0
            self._draw_metric_card(
                painter, rect, "Power", val, "W", accent_hex=z_col, badge_text=badge, progress_ratio=ratio
            )
        elif kind == "speed":
            spd = sample.speed_mps if sample else None
            if spd is not None:
                conv = spd * 2.23693629 if imperial else spd * 3.6
                val = f"{conv:.1f}"
                ratio = conv / (45.0 if imperial else 72.0)
            else:
                val = "--"
                ratio = 0.0
            unit = "MPH" if imperial else "KM/H"
            self._draw_metric_card(
                painter, rect, "Speed", val, unit, accent_hex="#00b4d8", progress_ratio=ratio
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
                painter, rect, "Cadence", val, "RPM", accent_hex="#a855f7", progress_ratio=ratio
            )
        elif kind == "grade":
            grd = sample.grade_pct if sample else None
            if grd is not None:
                val = f"{grd:+.1f}"
                col = "#ef4444" if grd >= 8.0 else ("#fb923c" if grd >= 4.0 else ("#38bdf8" if grd <= -3.0 else "#22c55e"))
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
            self._draw_metric_card(painter, rect, "Distance", val, unit, accent_hex="#60a5fa")
        elif kind == "elapsed_time":
            val = format_elapsed_time(sample.elapsed_s) if sample else "00:00"
            self._draw_metric_card(painter, rect, "Time", val, "", accent_hex="#e2e8f0")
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
        boxless = theme in ("virb_white", "stripped_back")
        is_white = theme == "virb_white"

        self._draw_card_bg(painter, rect, accent_hex="#38bdf8")
        pad = max(8.0, min(rect.width(), rect.height()) * 0.09)
        title_h = 0.0 if theme == "stripped_back" else max(12.0, rect.height() * 0.12)

        if title_h > 0:
            title_font = QFont("Segoe UI", max(6, int(rect.height() * 0.075)))
            title_font.setBold(True)
            painter.setFont(title_font)
            label = "ROUTE" + (" (PRIVACY)" if self.layout.privacy_radius_m > 0 else "")
            t_rect = QRectF(rect.left() + pad, rect.top() + 5.0, rect.width() - pad * 2, title_h)
            if boxless:
                self._draw_shadow_text(painter, t_rect, Qt.AlignLeft | Qt.AlignVCenter, label, QColor(255, 255, 255, 235))
            else:
                painter.setPen(QColor(186, 198, 214, 225))
                painter.drawText(t_rect, Qt.AlignLeft | Qt.AlignVCenter, label)

        plot = QRectF(
            rect.left() + pad,
            rect.top() + title_h + 5.0,
            max(10.0, rect.width() - pad * 2),
            max(10.0, rect.height() - title_h - pad - 5.0),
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

        line_w = max(2.0, min(plot.width(), plot.height()) * 0.024)
        painter.setBrush(Qt.NoBrush)
        if boxless:
            # Drop shadow behind crisp white VIRB route outline
            painter.save()
            painter.translate(1.5, 1.5)
            painter.setPen(QPen(QColor(0, 0, 0, 165), line_w + 1.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.drawPath(route_path)
            painter.restore()
            painter.setPen(QPen(QColor(255, 255, 255, 230), line_w, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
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
                    r = max(4.2, line_w * 2.1)
                    if is_white:
                        painter.setPen(QPen(QColor(0, 0, 0, 210), 1.8))
                        painter.setBrush(QColor(255, 255, 255, 255))
                        painter.drawEllipse(QPointF(cx, cy), r, r)
                    else:
                        painter.setPen(Qt.NoPen)
                        painter.setBrush(QColor(0, 180, 216, 95))
                        painter.drawEllipse(QPointF(cx, cy), r * 1.8, r * 1.8)
                        painter.setBrush(QColor("#00e5ff"))
                        painter.setPen(QPen(QColor(255, 255, 255, 240), 1.5))
                        painter.drawEllipse(QPointF(cx, cy), r, r)

    def _draw_elevation_profile(
        self,
        painter: QPainter,
        rect: QRectF,
        sample: Optional[TelemetrySample],
    ) -> None:
        theme = self.layout.theme
        boxless = theme in ("virb_white", "stripped_back")
        is_white = theme == "virb_white"

        self._draw_card_bg(painter, rect, accent_hex="#34d399")
        pad = max(8.0, rect.width() * 0.04)
        title_h = max(12.0, rect.height() * 0.20)

        title_font = QFont("Segoe UI", max(6, int(rect.height() * 0.11)))
        title_font.setBold(True)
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
            painter.setPen(QColor(186, 198, 214, 225))
            painter.drawText(header_rect, Qt.AlignLeft | Qt.AlignVCenter, "ELEVATION")
            if header_right:
                painter.setPen(QColor("#34d399"))
                painter.drawText(header_rect, Qt.AlignRight | Qt.AlignVCenter, header_right)

        plot = QRectF(
            rect.left() + pad,
            rect.top() + title_h + 5.0,
            max(10.0, rect.width() - pad * 2),
            max(10.0, rect.height() - title_h - pad - 4.0),
        )

        if len(self._elev_profile) < 2:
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
        if boxless:
            fill_grad.setColorAt(0.0, QColor(255, 255, 255, 75))
            fill_grad.setColorAt(1.0, QColor(255, 255, 255, 8))
            stroke_col = QColor(255, 255, 255, 235)
        else:
            fill_grad.setColorAt(0.0, QColor(52, 211, 153, 120))
            fill_grad.setColorAt(1.0, QColor(52, 211, 153, 12))
            stroke_col = QColor("#34d399")

        painter.fillPath(fill_path, fill_grad)
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(stroke_col, max(1.8, rect.height() * 0.02)))
        painter.drawPath(line_path)

        # Current climb cursor
        if sample and sample.distance_m is not None:
            nx = max(0.0, min(1.0, (sample.distance_m - d_min) / d_span))
            cx = plot.left() + nx * plot.width()
            painter.setPen(QPen(QColor(255, 255, 255, 175), 1.2, Qt.DashLine))
            painter.drawLine(QPointF(cx, plot.top()), QPointF(cx, plot.bottom()))

            if sample.altitude_m is not None:
                ny = max(0.0, min(1.0, (sample.altitude_m - a_min) / a_span))
                cy = plot.bottom() - ny * plot.height()
                r = max(3.8, rect.height() * 0.042)
                painter.setBrush(QColor("#ffffff") if is_white else QColor("#facc15"))
                painter.setPen(QPen(QColor(15, 23, 42, 230), 1.5))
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
