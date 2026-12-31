"""Interactive GPS route mini-map with zoom, click-to-snap, and route slider for aligning telemetry offset."""

from __future__ import annotations

import math
from typing import List, Optional, Tuple

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from app.fit_parser import TelemetrySample, TelemetrySeries
from app.overlay_renderer import format_elapsed_time


def _compass_label(heading_deg: float) -> str:
    dirs = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
    idx = int(round((heading_deg % 360.0) / 45.0)) % 8
    return dirs[idx]


class SyncMapCanvas(QWidget):
    """Clickable, zoomable GPS route canvas showing live position and heading arrow."""

    activity_time_selected = Signal(float)  # elapsed_s inside FIT series

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._series: Optional[TelemetrySeries] = None
        # Normalized [0..1]x[0..1] route coords paired with elapsed_s
        self._pts: List[Tuple[float, float, float]] = []
        self._current_elapsed: float = 0.0
        self._zoom: float = 1.0  # 1.0 = full route, 4.0 / 12.0 = zoomed corner view
        self._dragging = False
        self._screen_pts: List[Tuple[float, float, float]] = []

        self.setMinimumHeight(185)
        self.setMaximumHeight(230)
        self.setCursor(Qt.CrossCursor)
        self.setToolTip("Click or drag along the route to line up a corner or landmark with the video")

    def set_series(self, series: Optional[TelemetrySeries]) -> None:
        self._series = series
        self._pts = []
        if series is not None:
            raw: List[Tuple[float, float, float]] = []
            for pt in series.points:
                if pt.lat is not None and pt.lon is not None:
                    raw.append((pt.lat, pt.lon, pt.elapsed_s))

            if len(raw) >= 2:
                # Keep up to ~900 points for smooth corner detail and fast click snapping
                if len(raw) > 900:
                    step = max(1, len(raw) // 900)
                    raw = raw[::step] + [raw[-1]]

                mean_lat = sum(p[0] for p in raw) / len(raw)
                cos_lat = max(0.05, math.cos(math.radians(mean_lat)))
                xs = [p[1] * cos_lat for p in raw]
                ys = [p[0] for p in raw]
                min_x, max_x = min(xs), max(xs)
                min_y, max_y = min(ys), max(ys)
                span = max(max_x - min_x, max_y - min_y, 1e-6)
                pad_x = (span - (max_x - min_x)) * 0.5
                pad_y = (span - (max_y - min_y)) * 0.5

                for lat, lon, el in raw:
                    nx = ((lon * cos_lat) - min_x + pad_x) / span
                    ny = 1.0 - ((lat - min_y + pad_y) / span)
                    self._pts.append((nx, ny, el))
        self.update()

    def set_zoom(self, zoom: float) -> None:
        self._zoom = max(1.0, min(20.0, float(zoom)))
        self.update()

    def set_current_elapsed(self, elapsed_s: float) -> None:
        self._current_elapsed = float(elapsed_s)
        self.update()

    def _current_pos_and_heading(self) -> Tuple[Optional[Tuple[float, float]], float]:
        if len(self._pts) < 2:
            return (None, 0.0)

        t = self._current_elapsed
        # Find bracketing point index by elapsed_s
        lo_idx = 0
        for i, (_, _, el) in enumerate(self._pts):
            if el <= t:
                lo_idx = i
            else:
                break
        hi_idx = min(len(self._pts) - 1, lo_idx + 1)

        x0, y0, t0 = self._pts[lo_idx]
        x1, y1, t1 = self._pts[hi_idx]
        if t1 > t0 and t0 <= t <= t1:
            alpha = (t - t0) / (t1 - t0)
            cx = x0 + (x1 - x0) * alpha
            cy = y0 + (y1 - y0) * alpha
        else:
            cx, cy = (x0, y0) if t <= t0 else (x1, y1)

        # Heading from nearby span (avoids jitter on stationary points)
        p_back = self._pts[max(0, lo_idx - 2)]
        p_fwd = self._pts[min(len(self._pts) - 1, hi_idx + 2)]
        dx = p_fwd[0] - p_back[0]
        dy = p_fwd[1] - p_back[1]  # screen Y increases downward
        if abs(dx) < 1e-7 and abs(dy) < 1e-7:
            heading_deg = 0.0
        else:
            # 0 deg = North (dy < 0), 90 deg = East (dx > 0)
            heading_deg = (math.degrees(math.atan2(dx, -dy)) + 360.0) % 360.0

        return ((cx, cy), heading_deg)

    def current_heading_deg(self) -> float:
        _, h = self._current_pos_and_heading()
        return h

    def _map_to_screen(
        self,
        nx: float,
        ny: float,
        plot: QRectF,
        center: Tuple[float, float],
    ) -> Tuple[float, float]:
        if self._zoom <= 1.001:
            return (plot.left() + nx * plot.width(), plot.top() + ny * plot.height())
        # Zoom centered on current rider position
        cx, cy = center
        sx = plot.center().x() + (nx - cx) * plot.width() * self._zoom
        sy = plot.center().y() + (ny - cy) * plot.height() * self._zoom
        return (sx, sy)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)

        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        bg = QPainterPath()
        bg.addRoundedRect(rect, 8.0, 8.0)
        p.fillPath(bg, QColor("#0a0e17"))
        p.setPen(QPen(QColor("#232e47"), 1.2))
        p.drawPath(bg)

        pad = 14.0
        plot = rect.adjusted(pad, pad, -pad, -pad)

        # Subtle coordinate grid
        p.save()
        p.setClipPath(bg)
        grid_pen = QPen(QColor(148, 163, 255, 16), 1.0)
        p.setPen(grid_pen)
        for i in range(1, 4):
            gx = rect.left() + (rect.width() * i) / 4.0
            gy = rect.top() + (rect.height() * i) / 4.0
            p.drawLine(QPointF(gx, rect.top()), QPointF(gx, rect.bottom()))
            p.drawLine(QPointF(rect.left(), gy), QPointF(rect.right(), gy))

        if len(self._pts) < 2:
            p.setPen(QColor("#64748b"))
            p.drawText(
                plot,
                Qt.AlignCenter,
                "Load a .fit file with GPS to align corners & landmarks",
            )
            p.restore()
            p.end()
            return

        cur_pos, heading_deg = self._current_pos_and_heading()
        center = cur_pos or (0.5, 0.5)

        # Project all points to screen coordinates for drawing & click snapping
        screen_pts: List[Tuple[float, float, float]] = []
        for nx, ny, el in self._pts:
            sx, sy = self._map_to_screen(nx, ny, plot, center)
            screen_pts.append((sx, sy, el))
        self._screen_pts = screen_pts

        # Full route (remaining) in muted slate
        full_path = QPainterPath()
        full_path.moveTo(screen_pts[0][0], screen_pts[0][1])
        for sx, sy, _ in screen_pts[1:]:
            full_path.lineTo(sx, sy)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor("#3b4866"), 2.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPath(full_path)

        # Traveled route up to current_elapsed in luminous indigo-cyan
        traveled = QPainterPath()
        started = False
        for sx, sy, el in screen_pts:
            if el > self._current_elapsed:
                break
            if not started:
                traveled.moveTo(sx, sy)
                started = True
            else:
                traveled.lineTo(sx, sy)
        if cur_pos is not None:
            csx, csy = self._map_to_screen(cur_pos[0], cur_pos[1], plot, center)
            if started:
                traveled.lineTo(csx, csy)
        if started:
            p.setPen(QPen(QColor("#38bdf8"), 3.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawPath(traveled)

        # Start (emerald) & finish (rose) markers
        p.setPen(QPen(QColor("#0a0e17"), 1.2))
        p.setBrush(QColor("#34d399"))
        p.drawEllipse(QPointF(screen_pts[0][0], screen_pts[0][1]), 4.5, 4.5)
        p.setBrush(QColor("#f43f5e"))
        p.drawEllipse(QPointF(screen_pts[-1][0], screen_pts[-1][1]), 4.5, 4.5)

        # Current position indigo glow + directional cyan heading arrow
        if cur_pos is not None:
            csx, csy = self._map_to_screen(cur_pos[0], cur_pos[1], plot, center)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(99, 102, 241, 80))
            p.drawEllipse(QPointF(csx, csy), 12.5, 12.5)

            p.save()
            p.translate(csx, csy)
            p.rotate(heading_deg)
            arrow = QPolygonF(
                [
                    QPointF(0.0, -9.0),
                    QPointF(6.5, 7.0),
                    QPointF(0.0, 3.5),
                    QPointF(-6.5, 7.0),
                ]
            )
            p.setBrush(QColor("#22d3ee"))
            p.setPen(QPen(QColor("#ffffff"), 1.4))
            p.drawPolygon(arrow)
            p.restore()

        # North compass & zoom badge
        badge_font = QFont()
        badge_font.setFamilies(["Inter", "Space Grotesk", "Segoe UI Variable Text", "Segoe UI"])
        badge_font.setPointSize(8)
        badge_font.setBold(True)
        p.setFont(badge_font)
        p.setPen(QColor("#8da2c8"))
        p.drawText(rect.adjusted(8, 5, -8, -5), Qt.AlignTop | Qt.AlignLeft, "N ↑")
        zoom_txt = "Full Route" if self._zoom <= 1.01 else f"{self._zoom:g}× Corner Zoom"
        p.drawText(rect.adjusted(8, 5, -8, -5), Qt.AlignTop | Qt.AlignRight, zoom_txt)

        p.restore()
        p.end()

    def _pick_nearest_elapsed(self, pos: QPointF) -> Optional[float]:
        if not self._screen_pts:
            return None
        px, py = pos.x(), pos.y()
        best_dist2 = float("inf")
        best_el: Optional[float] = None
        for sx, sy, el in self._screen_pts:
            d2 = (sx - px) ** 2 + (sy - py) ** 2
            if d2 < best_dist2:
                best_dist2 = d2
                best_el = el
        return best_el

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton and self._screen_pts:
            self._dragging = True
            el = self._pick_nearest_elapsed(event.position())
            if el is not None:
                self._current_elapsed = el
                self.update()
                self.activity_time_selected.emit(el)

    def mouseMoveEvent(self, event) -> None:
        if self._dragging and self._screen_pts:
            el = self._pick_nearest_elapsed(event.position())
            if el is not None:
                self._current_elapsed = el
                self.update()
                self.activity_time_selected.emit(el)

    def mouseReleaseEvent(self, event) -> None:
        self._dragging = False


class SyncMapWidget(QWidget):
    """Landmark/Corner alignment panel combining interactive mini-map, route slider, and fine nudges."""

    activity_time_selected = Signal(float)  # User picked a specific elapsed_s on the FIT route
    offset_nudge_requested = Signal(float)  # Delta seconds to add to telemetry_offset_s

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._series: Optional[TelemetrySeries] = None
        self._syncing = False

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 4, 0, 0)
        root.setSpacing(6)

        # Header + zoom buttons
        hdr = QHBoxLayout()
        hdr.setSpacing(4)
        lbl = QLabel("Corner / Landmark Map Sync")
        lbl.setStyleSheet("color: #cbd5e1; font-weight: 600;")
        hdr.addWidget(lbl)
        hdr.addStretch(1)

        self._zoom_btns: List[Tuple[float, QPushButton]] = []
        for z_val, z_lbl in ((1.0, "Full"), (4.0, "4×"), (12.0, "12×")):
            b = QPushButton(z_lbl)
            b.setCheckable(True)
            b.setFixedHeight(22)
            b.setStyleSheet("QPushButton { padding: 1px 7px; font-size: 11px; }")
            b.clicked.connect(lambda _=False, z=z_val: self._on_zoom_clicked(z))
            hdr.addWidget(b)
            self._zoom_btns.append((z_val, b))
        self._zoom_btns[0][1].setChecked(True)
        root.addLayout(hdr)

        # Interactive GPS route canvas
        self.map_canvas = SyncMapCanvas(self)
        self.map_canvas.activity_time_selected.connect(self._on_map_picked_elapsed)
        root.addWidget(self.map_canvas)

        # Full-ride route position slider
        slider_row = QHBoxLayout()
        slider_row.setSpacing(6)
        lbl_route = QLabel("Route:")
        lbl_route.setStyleSheet("color: #94a3b8; font-size: 11px;")
        slider_row.addWidget(lbl_route)

        self._slider_route = QSlider(Qt.Horizontal)
        self._slider_route.setRange(0, 10000)
        self._slider_route.setValue(0)
        self._slider_route.setEnabled(False)
        self._slider_route.setToolTip("Drag along the GPS route to match the landmark shown in the video")
        self._slider_route.valueChanged.connect(self._on_route_slider_changed)
        slider_row.addWidget(self._slider_route, 1)
        root.addLayout(slider_row)

        # Fine nudge buttons
        nudge_row = QHBoxLayout()
        nudge_row.setSpacing(3)
        for delta, text in (
            (-5.0, "-5s"),
            (-1.0, "-1s"),
            (-0.2, "-0.2s"),
            (0.2, "+0.2s"),
            (1.0, "+1s"),
            (5.0, "+5s"),
        ):
            btn = QPushButton(text)
            btn.setFixedHeight(24)
            btn.setStyleSheet("QPushButton { padding: 2px 4px; font-size: 11px; }")
            btn.clicked.connect(lambda _=False, d=delta: self.offset_nudge_requested.emit(d))
            nudge_row.addWidget(btn)
        root.addLayout(nudge_row)

        # Live readout strip
        self._lbl_readout = QLabel("Load a .fit file, pause on a corner, then drag the slider or click the map.")
        self._lbl_readout.setWordWrap(True)
        self._lbl_readout.setStyleSheet("color: #94a3b8; font-size: 11px;")
        root.addWidget(self._lbl_readout)

    def set_series(self, series: Optional[TelemetrySeries]) -> None:
        self._series = series
        self.map_canvas.set_series(series)
        self._slider_route.setEnabled(series is not None and series.duration_s > 0.0)
        if series is None:
            self._lbl_readout.setText(
                "Load a .fit file, pause on a corner, then drag the slider or click the map."
            )

    def set_current_sample(self, sample: Optional[TelemetrySample], units: str = "metric") -> None:
        if self._series is None or sample is None:
            return
        clamped = max(0.0, min(self._series.duration_s, sample.elapsed_s))
        self.map_canvas.set_current_elapsed(clamped)

        self._syncing = True
        try:
            if self._series.duration_s > 0.0:
                pos = int(round((clamped / self._series.duration_s) * 10000.0))
                self._slider_route.setValue(max(0, min(10000, pos)))
        finally:
            self._syncing = False

        parts = [f"FIT {format_elapsed_time(clamped)}"]
        if sample.speed_mps is not None:
            if units == "imperial":
                parts.append(f"{sample.speed_mps * 2.23694:.1f} mph")
            else:
                parts.append(f"{sample.speed_mps * 3.6:.1f} km/h")
        if sample.power_w is not None:
            parts.append(f"{sample.power_w:.0f} W")
        if sample.grade_pct is not None:
            parts.append(f"{sample.grade_pct:+.1f}%")
        heading = _compass_label(self.map_canvas.current_heading_deg())
        parts.append(f"Dir {heading}")
        if not sample.in_bounds:
            parts.append("(outside FIT range)")
        self._lbl_readout.setText("  |  ".join(parts))

    def _on_zoom_clicked(self, zoom: float) -> None:
        for z_val, btn in self._zoom_btns:
            btn.setChecked(abs(z_val - zoom) < 1e-3)
        self.map_canvas.set_zoom(zoom)

    def _on_map_picked_elapsed(self, elapsed_s: float) -> None:
        if self._series is not None and self._series.duration_s > 0.0:
            self._syncing = True
            try:
                pos = int(round((elapsed_s / self._series.duration_s) * 10000.0))
                self._slider_route.setValue(max(0, min(10000, pos)))
            finally:
                self._syncing = False
        self.activity_time_selected.emit(elapsed_s)

    def _on_route_slider_changed(self, value: int) -> None:
        if self._syncing or self._series is None or self._series.duration_s <= 0.0:
            return
        elapsed_s = (value / 10000.0) * self._series.duration_s
        self.map_canvas.set_current_elapsed(elapsed_s)
        self.activity_time_selected.emit(elapsed_s)
