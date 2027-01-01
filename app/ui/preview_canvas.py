"""Interactive QGraphicsView canvas with 720p preview, Before/After grading, and draggable/resizable gauges."""

from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsItem,
    QGraphicsLineItem,
    QGraphicsObject,
    QGraphicsPixmapItem,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsView,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.fit_parser import TelemetrySample
from app.gauge_layout import GaugeDescriptor, GaugeLayout
from app.overlay_renderer import OverlayRenderer

SNAP_THRESHOLD_PX = 8.0
RESIZE_HANDLE_SIZE = 14.0


class GaugeGraphicsItem(QGraphicsObject):
    """Draggable and corner-resizable telemetry gauge overlay item inside QGraphicsScene."""

    moved_or_resized = Signal(str)  # gauge kind
    selected_changed = Signal(str)

    def __init__(
        self,
        gauge: GaugeDescriptor,
        canvas_w: int,
        canvas_h: int,
        snap_provider,
    ) -> None:
        super().__init__()
        self.gauge = gauge
        self.canvas_w = canvas_w
        self.canvas_h = canvas_h
        self._snap_provider = snap_provider

        self._pixmap = QPixmap()
        self._resizing = False
        self._resize_start_scene = QPointF()
        self._resize_start_scale = gauge.scale
        self._base_w = gauge.width * canvas_w
        self._base_h = gauge.height * canvas_h

        self.setFlags(
            QGraphicsItem.ItemIsMovable
            | QGraphicsItem.ItemIsSelectable
            | QGraphicsItem.ItemSendsGeometryChanges
        )
        self.setAcceptHoverEvents(True)
        self.setZValue(10.0)
        self._sync_pos_from_descriptor()

    def _sync_pos_from_descriptor(self) -> None:
        gx, gy, gw, gh = self.gauge.pixel_rect(self.canvas_w, self.canvas_h)
        self._width = float(gw)
        self._height = float(gh)
        self._base_w = self.gauge.width * self.canvas_w
        self._base_h = self.gauge.height * self.canvas_h
        self.prepareGeometryChange()
        self.setPos(float(gx), float(gy))

    def update_canvas_size(self, canvas_w: int, canvas_h: int) -> None:
        self.canvas_w = canvas_w
        self.canvas_h = canvas_h
        self._sync_pos_from_descriptor()

    def set_rendered_image(self, image: QImage) -> None:
        self._pixmap = QPixmap.fromImage(image)
        self.update()

    def boundingRect(self) -> QRectF:
        return QRectF(0.0, 0.0, self._width, self._height)

    def _handle_rect(self) -> QRectF:
        return QRectF(
            self._width - RESIZE_HANDLE_SIZE,
            self._height - RESIZE_HANDLE_SIZE,
            RESIZE_HANDLE_SIZE,
            RESIZE_HANDLE_SIZE,
        )

    def paint(self, painter: QPainter, option, widget=None) -> None:
        if not self._pixmap.isNull():
            painter.drawPixmap(self.boundingRect().toRect(), self._pixmap)

        if self.isSelected():
            pen = QPen(QColor("#818cf8"), 1.6, Qt.DashLine)
            painter.setPen(pen)
            painter.setBrush(Qt.NoBrush)
            painter.drawRect(self.boundingRect().adjusted(1, 1, -1, -1))

            # Bottom-right resize handle
            hr = self._handle_rect()
            painter.setPen(QPen(QColor("#090b10"), 1.2))
            painter.setBrush(QBrush(QColor("#22d3ee")))
            painter.drawRoundedRect(hr, 4.0, 4.0)

    def hoverMoveEvent(self, event) -> None:
        if self.isSelected() and self._handle_rect().contains(event.pos()):
            self.setCursor(Qt.SizeFDiagCursor)
        else:
            self.setCursor(Qt.OpenHandCursor)
        super().hoverMoveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton and self._handle_rect().contains(event.pos()):
            self._resizing = True
            self._resize_start_scene = event.scenePos()
            self._resize_start_scale = self.gauge.scale
            self.setCursor(Qt.SizeFDiagCursor)
            event.accept()
            return
        self.setCursor(Qt.ClosedHandCursor)
        super().mousePressEvent(event)
        self.selected_changed.emit(self.gauge.kind)

    def mouseMoveEvent(self, event) -> None:
        if self._resizing:
            delta = event.scenePos() - self._resize_start_scene
            base_diag = max(32.0, self._base_w)
            new_scale = self._resize_start_scale + (delta.x() / base_diag)
            new_scale = max(0.4, min(2.8, new_scale))
            if abs(new_scale - self.gauge.scale) > 0.005:
                self.gauge.scale = new_scale
                _, _, gw, gh = self.gauge.pixel_rect(self.canvas_w, self.canvas_h)
                self.prepareGeometryChange()
                self._width = float(gw)
                self._height = float(gh)
                # Keep inside canvas bounds
                px = max(0.0, min(self.pos().x(), max(0.0, self.canvas_w - self._width)))
                py = max(0.0, min(self.pos().y(), max(0.0, self.canvas_h - self._height)))
                self.setPos(px, py)
                self.gauge.x = px / float(self.canvas_w)
                self.gauge.y = py / float(self.canvas_h)
                self.moved_or_resized.emit(self.gauge.kind)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._resizing:
            self._resizing = False
            self.setCursor(Qt.OpenHandCursor)
            self.moved_or_resized.emit(self.gauge.kind)
            event.accept()
            return
        self.setCursor(Qt.OpenHandCursor)
        super().mouseReleaseEvent(event)
        self._snap_provider(self.gauge.kind, None, clear_only=True)
        self.moved_or_resized.emit(self.gauge.kind)

    def itemChange(self, change, value):
        if change == QGraphicsItem.ItemPositionChange and self.scene() is not None and not self._resizing:
            pos: QPointF = value
            max_x = max(0.0, self.canvas_w - self._width)
            max_y = max(0.0, self.canvas_h - self._height)
            nx = max(0.0, min(pos.x(), max_x))
            ny = max(0.0, min(pos.y(), max_y))

            snapped_x, snapped_y = self._snap_provider(
                self.gauge.kind,
                QRectF(nx, ny, self._width, self._height),
                clear_only=False,
            )
            nx = max(0.0, min(snapped_x, max_x))
            ny = max(0.0, min(snapped_y, max_y))
            self.gauge.x = nx / float(self.canvas_w)
            self.gauge.y = ny / float(self.canvas_h)
            return QPointF(nx, ny)
        return super().itemChange(change, value)


class _FitGraphicsView(QGraphicsView):
    """QGraphicsView that smoothly fits the scene rectangle on resize."""

    def __init__(self, scene: QGraphicsScene, parent=None) -> None:
        super().__init__(scene, parent)
        self.setRenderHints(
            QPainter.Antialiasing
            | QPainter.SmoothPixmapTransform
            | QPainter.TextAntialiasing
        )
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFrameShape(QFrame.NoFrame)
        self.setBackgroundBrush(QBrush(QColor("#07090f")))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self.scene() is not None and not self.scene().sceneRect().isNull():
            self.fitInView(self.scene().sceneRect(), Qt.KeepAspectRatio)


class PreviewCanvas(QWidget):
    """Interactive preview canvas displaying 720p video frames, grading toggle, fullscreen toggle, and live gauges."""

    layout_changed = Signal()
    gauge_selected = Signal(str)
    before_after_toggled = Signal(bool)
    fullscreen_toggled = Signal(bool)
    play_toggle_requested = Signal()

    def __init__(self, layout: GaugeLayout, parent=None) -> None:
        super().__init__(parent)
        self._layout = layout
        self._renderer = OverlayRenderer(layout=layout, series=None)
        self._last_sample: Optional[TelemetrySample] = None
        self._raw_frame: Optional[QImage] = None
        self._graded_frame: Optional[QImage] = None
        self._show_before: bool = False
        self._transparent_mode: bool = False
        self._is_fullscreen: bool = False

        self._canvas_w, self._canvas_h = self._dimensions_for_aspect(layout.aspect_ratio)
        self._gauge_items: Dict[str, GaugeGraphicsItem] = {}
        self._guide_lines: List[QGraphicsLineItem] = []

        self._scene = QGraphicsScene(0, 0, self._canvas_w, self._canvas_h, self)
        self._bg_rect = QGraphicsRectItem(0, 0, self._canvas_w, self._canvas_h)
        self._bg_rect.setBrush(QBrush(QColor("#0d111a")))
        self._bg_rect.setPen(QPen(QColor("#242e45"), 1.5))
        self._bg_rect.setZValue(0.0)
        self._scene.addItem(self._bg_rect)

        self._video_item = QGraphicsPixmapItem()
        self._video_item.setZValue(1.0)
        self._scene.addItem(self._video_item)

        self._fade_rect = QGraphicsRectItem(0, 0, self._canvas_w, self._canvas_h)
        self._fade_rect.setBrush(QBrush(QColor(0, 0, 0, 255)))
        self._fade_rect.setPen(QPen(Qt.NoPen))
        self._fade_rect.setOpacity(0.0)
        self._fade_rect.setZValue(2.0)
        self._fade_rect.setAcceptedMouseButtons(Qt.NoButton)
        self._scene.addItem(self._fade_rect)

        self._bumper_item = QGraphicsPixmapItem()
        self._bumper_item.setZValue(25.0)
        self._bumper_item.setAcceptedMouseButtons(Qt.NoButton)
        self._scene.addItem(self._bumper_item)

        self._view = _FitGraphicsView(self._scene, self)

        # Compact header bar above preview
        header = QHBoxLayout()
        header.setContentsMargins(6, 4, 6, 2)
        header.setSpacing(6)
        self._lbl_canvas_info = QLabel("Preview  16:9  (1280×720)")
        self._lbl_canvas_info.setStyleSheet("color: #94a3b8; font-weight: 600;")
        header.addWidget(self._lbl_canvas_info)
        header.addStretch(1)

        self._btn_fs_play = QPushButton("▶ Play")
        self._btn_fs_play.setProperty("accent", "true")
        self._btn_fs_play.setToolTip("Play / Pause (Space)")
        self._btn_fs_play.setVisible(False)
        self._btn_fs_play.clicked.connect(self.play_toggle_requested.emit)
        header.addWidget(self._btn_fs_play)

        self._btn_before_after = QPushButton("Before / After: Graded")
        self._btn_before_after.setCheckable(True)
        self._btn_before_after.setToolTip("Toggle between original ungraded footage and live colour grading")
        self._btn_before_after.toggled.connect(self._on_before_after_toggled)
        header.addWidget(self._btn_before_after)

        self._btn_fullscreen = QPushButton("⛶ Full Screen")
        self._btn_fullscreen.setCheckable(True)
        self._btn_fullscreen.setToolTip("Toggle full-screen preview (F11 / Esc to exit)")
        self._btn_fullscreen.toggled.connect(self._on_fullscreen_btn_toggled)
        header.addWidget(self._btn_fullscreen)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(2)
        root.addLayout(header)
        root.addWidget(self._view, 1)

        self.rebuild_gauges()

    def _on_fullscreen_btn_toggled(self, checked: bool) -> None:
        self._is_fullscreen = checked
        self._btn_fullscreen.setText("✕ Exit Full Screen (Esc)" if checked else "⛶ Full Screen")
        self._btn_fs_play.setVisible(checked)
        self.fullscreen_toggled.emit(checked)

    def set_fullscreen_state(self, active: bool) -> None:
        """Synchronize button label without emitting duplicate toggle signals."""
        self._is_fullscreen = active
        self._btn_fullscreen.blockSignals(True)
        self._btn_fullscreen.setChecked(active)
        self._btn_fullscreen.setText("✕ Exit Full Screen (Esc)" if active else "⛶ Full Screen")
        self._btn_fullscreen.blockSignals(False)
        self._btn_fs_play.setVisible(active)
        self._view.fitInView(self._scene.sceneRect(), Qt.KeepAspectRatio)

    def set_playing_state(self, playing: bool) -> None:
        self._btn_fs_play.setText("⏸ Pause" if playing else "▶ Play")

    @staticmethod
    def _dimensions_for_aspect(aspect: str) -> Tuple[int, int]:
        # Cap preview decode & canvas at 720p height for snappy scrubbing
        if aspect == "9:16":
            return (406, 720)
        return (1280, 720)

    @property
    def preview_size(self) -> Tuple[int, int]:
        return (self._canvas_w, self._canvas_h)

    def set_telemetry_series(self, series) -> None:
        self._renderer.set_series(series)
        self.refresh_overlays(self._last_sample)

    def set_layout(self, layout: GaugeLayout, transparent_mode: bool = False) -> None:
        self._layout = layout
        self._transparent_mode = transparent_mode
        self._renderer.set_layout(layout)
        new_w, new_h = self._dimensions_for_aspect(layout.aspect_ratio)
        if (new_w, new_h) != (self._canvas_w, self._canvas_h):
            self._canvas_w, self._canvas_h = new_w, new_h
            self._scene.setSceneRect(0, 0, new_w, new_h)
            self._bg_rect.setRect(0, 0, new_w, new_h)
            self._fade_rect.setRect(0, 0, new_w, new_h)
            self._view.fitInView(self._scene.sceneRect(), Qt.KeepAspectRatio)

        mode_tag = "Overlay Alpha" if transparent_mode else f"{layout.aspect_ratio}"
        self._lbl_canvas_info.setText(f"Preview  {mode_tag}  ({self._canvas_w}×{self._canvas_h})")
        self._update_backdrop_style()
        self.rebuild_gauges()
        self._update_video_pixmap()

    def _update_backdrop_style(self) -> None:
        if self._transparent_mode:
            # Checkerboard brush to make alpha transparency obvious
            tile = QPixmap(24, 24)
            p = QPainter(tile)
            p.fillRect(0, 0, 24, 24, QColor("#1f2430"))
            p.fillRect(0, 0, 12, 12, QColor("#2b3242"))
            p.fillRect(12, 12, 12, 12, QColor("#2b3242"))
            p.end()
            self._bg_rect.setBrush(QBrush(tile))
        else:
            self._bg_rect.setBrush(QBrush(QColor("#141821")))

    def set_video_frames(
        self,
        raw_frame: Optional[QImage],
        graded_frame: Optional[QImage],
    ) -> None:
        self._raw_frame = raw_frame
        self._graded_frame = graded_frame
        self._update_video_pixmap()

    def set_before_after(self, show_before: bool) -> None:
        self._btn_before_after.setChecked(show_before)

    def _on_before_after_toggled(self, checked: bool) -> None:
        self._show_before = checked
        self._btn_before_after.setText(
            "Before / After: Original" if checked else "Before / After: Graded"
        )
        self._update_video_pixmap()
        self.before_after_toggled.emit(checked)

    def _update_video_pixmap(self) -> None:
        if self._transparent_mode:
            self._video_item.setPixmap(QPixmap())
            return
        img = self._raw_frame if self._show_before else (self._graded_frame or self._raw_frame)
        if img is None or img.isNull():
            self._video_item.setPixmap(QPixmap())
            return
        pix = QPixmap.fromImage(img)
        if pix.width() != self._canvas_w or pix.height() != self._canvas_h:
            pix = pix.scaled(self._canvas_w, self._canvas_h, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        self._video_item.setPixmap(pix)

    def rebuild_gauges(self) -> None:
        self._clear_guides()
        for item in self._gauge_items.values():
            self._scene.removeItem(item)
        self._gauge_items.clear()

        for kind, desc in self._layout.gauges.items():
            if not desc.visible:
                continue
            item = GaugeGraphicsItem(desc, self._canvas_w, self._canvas_h, self._compute_snap)
            item.moved_or_resized.connect(self._on_gauge_moved_or_resized)
            item.selected_changed.connect(self.gauge_selected.emit)
            self._scene.addItem(item)
            self._gauge_items[kind] = item

        self.refresh_overlays(self._last_sample)
        self._view.fitInView(self._scene.sceneRect(), Qt.KeepAspectRatio)

    def refresh_overlays(self, sample: Optional[TelemetrySample]) -> None:
        self._last_sample = sample
        self._renderer.set_layout(self._layout)
        for kind, item in self._gauge_items.items():
            desc = self._layout.gauges.get(kind)
            if desc is None or not desc.visible:
                continue
            _, _, gw, gh = desc.pixel_rect(self._canvas_w, self._canvas_h)
            img = self._renderer.render_single_gauge(desc, sample, gw, gh)
            item.set_rendered_image(img)

    def update_intro_outro_preview(
        self,
        intro_outro,
        timeline_time_s: float,
        total_duration_s: float,
    ) -> None:
        """Render live black fade-in/out, HUD fade, and start/end logo bumpers on the preview canvas."""
        if intro_outro is None or not intro_outro.is_active() or total_duration_s <= 0.2 or self._transparent_mode:
            self._fade_rect.setOpacity(0.0)
            self._bumper_item.setPixmap(QPixmap())
            for item in self._gauge_items.values():
                item.setOpacity(1.0)
            return

        dark = intro_outro.video_black_opacity_at(timeline_time_s, total_duration_s)
        self._fade_rect.setOpacity(dark)

        hud_a = intro_outro.hud_alpha_at(timeline_time_s, total_duration_s)
        for item in self._gauge_items.values():
            item.setOpacity(hud_a)

        bumper = self._renderer.render_bumper_image(
            self._canvas_w, self._canvas_h, intro_outro, timeline_time_s, total_duration_s
        )
        if bumper is not None:
            self._bumper_item.setPixmap(QPixmap.fromImage(bumper))
        else:
            self._bumper_item.setPixmap(QPixmap())

    def _on_gauge_moved_or_resized(self, kind: str) -> None:
        item = self._gauge_items.get(kind)
        desc = self._layout.gauges.get(kind)
        if item is not None and desc is not None:
            _, _, gw, gh = desc.pixel_rect(self._canvas_w, self._canvas_h)
            img = self._renderer.render_single_gauge(desc, self._last_sample, gw, gh)
            item.set_rendered_image(img)
        self.layout_changed.emit()

    def _clear_guides(self) -> None:
        for line in self._guide_lines:
            self._scene.removeItem(line)
        self._guide_lines.clear()

    def _add_guide(self, x1: float, y1: float, x2: float, y2: float) -> None:
        line = QGraphicsLineItem(x1, y1, x2, y2)
        line.setPen(QPen(QColor(0, 212, 255, 190), 1.0, Qt.DashLine))
        line.setZValue(50.0)
        self._scene.addItem(line)
        self._guide_lines.append(line)

    def _compute_snap(
        self,
        moving_kind: str,
        rect: Optional[QRectF],
        clear_only: bool = False,
    ) -> Tuple[float, float]:
        self._clear_guides()
        if clear_only or rect is None:
            return (0.0, 0.0)

        nx = rect.left()
        ny = rect.top()
        w = rect.width()
        h = rect.height()

        # Candidate X snap targets: safe margins, center, and other gauges' edges
        margin_x = self._canvas_w * 0.03
        margin_y = self._canvas_h * 0.03
        x_targets = [margin_x, self._canvas_w * 0.5, self._canvas_w - margin_x]
        y_targets = [margin_y, self._canvas_h * 0.5, self._canvas_h - margin_y]

        for other_kind, other_item in self._gauge_items.items():
            if other_kind == moving_kind:
                continue
            orct = other_item.sceneBoundingRect()
            x_targets.extend([orct.left(), orct.center().x(), orct.right()])
            y_targets.extend([orct.top(), orct.center().y(), orct.bottom()])

        snapped_x = nx
        best_dx = SNAP_THRESHOLD_PX
        guide_x: Optional[float] = None
        for tx in x_targets:
            for anchor, offset in ((nx, 0.0), (nx + w * 0.5, -w * 0.5), (nx + w, -w)):
                d = abs(anchor - tx)
                if d < best_dx:
                    best_dx = d
                    snapped_x = tx + offset
                    guide_x = tx

        snapped_y = ny
        best_dy = SNAP_THRESHOLD_PX
        guide_y: Optional[float] = None
        for ty in y_targets:
            for anchor, offset in ((ny, 0.0), (ny + h * 0.5, -h * 0.5), (ny + h, -h)):
                d = abs(anchor - ty)
                if d < best_dy:
                    best_dy = d
                    snapped_y = ty + offset
                    guide_y = ty

        if guide_x is not None:
            self._add_guide(guide_x, 0.0, guide_x, float(self._canvas_h))
        if guide_y is not None:
            self._add_guide(0.0, guide_y, float(self._canvas_w), guide_y)

        return (snapped_x, snapped_y)
