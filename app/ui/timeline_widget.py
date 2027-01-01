"""Multi-clip timeline & splicer strip with thumbnails, highlight markers, trims, speed, transitions, and PiP lane."""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.timeline import (
    SUPPORTED_TRANSITIONS,
    Timeline,
    TimelineHighlight,
)

SPEED_PRESETS = [0.5, 0.75, 1.0, 1.5, 2.0, 4.0, 8.0]
RULER_H = 26
TRACK_TOP = 32
TRACK_H = 66
EDGE_HANDLE_PX = 8


def _fmt_tc(seconds: float) -> str:
    s = max(0.0, seconds)
    mins = int(s // 60)
    rem = s - mins * 60
    return f"{mins:02d}:{rem:04.1f}"


class TimelineTrackCanvas(QWidget):
    """Custom-painted interactive timeline ruler, clip strip, highlight markers, and playhead."""

    playhead_changed = Signal(float)
    clip_selected = Signal(int)
    clip_trimmed = Signal(int, float, float)  # (index, new_in, new_out)
    highlight_clicked = Signal(float, str)

    def __init__(self, timeline: Timeline, parent=None) -> None:
        super().__init__(parent)
        self._timeline = timeline
        self._playhead: float = 0.0
        self._selected_index: int = -1
        self._thumbnails: Dict[str, List[QPixmap]] = {}
        self._highlights: List[TimelineHighlight] = []

        self._dragging_playhead = False
        self._dragging_trim: Optional[str] = None  # "left" or "right"
        self._trim_clip_index: int = -1

        self.setMinimumHeight(112)
        self.setMaximumHeight(140)
        self.setMouseTracking(True)

    def set_timeline(self, timeline: Timeline) -> None:
        self._timeline = timeline
        if self._selected_index >= len(timeline.clips):
            self._selected_index = len(timeline.clips) - 1
        self.update()

    def set_playhead(self, t: float) -> None:
        total = max(0.0, self._timeline.output_duration())
        self._playhead = max(0.0, min(t, total))
        self.update()

    def set_selected_index(self, idx: int) -> None:
        self._selected_index = idx
        self.update()

    def set_clip_thumbnails(self, clip_id: str, images: List[QImage]) -> None:
        self._thumbnails[clip_id] = [QPixmap.fromImage(img) for img in images if not img.isNull()]
        self.update()

    def set_highlights(self, highlights: List[TimelineHighlight]) -> None:
        self._highlights = list(highlights)
        self.update()

    def _pad_left(self) -> float:
        return 12.0

    def _usable_width(self) -> float:
        return max(40.0, float(self.width()) - 24.0)

    def _time_to_x(self, t: float) -> float:
        total = max(0.1, self._timeline.output_duration())
        return self._pad_left() + (t / total) * self._usable_width()

    def _x_to_time(self, x: float) -> float:
        total = max(0.0, self._timeline.output_duration())
        if total <= 0.0:
            return 0.0
        frac = (x - self._pad_left()) / self._usable_width()
        return max(0.0, min(total, frac * total))

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.fillRect(self.rect(), QColor("#0b0e16"))

        # Ruler background
        p.fillRect(0, 0, self.width(), RULER_H, QColor("#101521"))
        p.setPen(QPen(QColor("#1f283d"), 1.0))
        p.drawLine(0, RULER_H, self.width(), RULER_H)

        video_dur = self._timeline.total_duration()
        intro_off = self._timeline.intro_slate_duration()
        outro_off = self._timeline.outro_slate_duration()
        total = self._timeline.output_duration()
        segs = self._timeline.segments()

        if not segs or total <= 0.0:
            p.setPen(QColor("#64748b"))
            p.drawText(
                QRectF(0, TRACK_TOP, self.width(), TRACK_H),
                Qt.AlignCenter,
                "Import GoPro videos or a folder to build your timeline",
            )
            p.end()
            return

        # Time ticks on ruler
        tick_count = max(4, min(14, self.width() // 90))
        tick_font = QFont()
        tick_font.setFamilies(["JetBrains Mono", "Cascadia Mono", "Consolas", "Inter", "Segoe UI"])
        tick_font.setPointSize(8)
        p.setFont(tick_font)
        for i in range(tick_count + 1):
            t = (total * i) / float(tick_count)
            tx = self._time_to_x(t)
            p.setPen(QColor("#384769"))
            p.drawLine(int(tx), RULER_H - 6, int(tx), RULER_H)
            p.setPen(QColor("#8da2c8"))
            p.drawText(QRectF(tx - 24, 2, 52, RULER_H - 8), Qt.AlignCenter, _fmt_tc(t))

        # Draw highlight markers on ruler (shifted by intro logo slate)
        for hl in self._highlights:
            hx = self._time_to_x(intro_off + hl.timeline_time_s)
            color = (
                QColor("#facc15")
                if hl.marker.kind == "peak_power"
                else (QColor("#22d3ee") if hl.marker.kind == "top_speed" else QColor("#fb7185"))
            )
            p.setBrush(color)
            p.setPen(Qt.NoPen)
            diamond = [
                QPointF(hx, 3),
                QPointF(hx + 5, 9),
                QPointF(hx, 15),
                QPointF(hx - 5, 9),
            ]
            p.drawPolygon(diamond)

        clip_font = QFont()
        clip_font.setFamilies(["Inter", "Space Grotesk", "Segoe UI Variable Text", "Segoe UI"])
        clip_font.setPointSize(8)
        clip_font.setBold(True)

        # Draw optional Start Logo Slate BEFORE Clip 1
        if intro_off > 0.05:
            sx1 = self._time_to_x(0.0)
            sx2 = self._time_to_x(intro_off)
            srect = QRectF(sx1, TRACK_TOP, max(18.0, sx2 - sx1), TRACK_H)
            p.fillRect(srect, QColor("#1e1b4b"))
            p.setPen(QPen(QColor("#818cf8"), 1.5))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(srect, 6.0, 6.0)
            p.setFont(clip_font)
            p.setPen(QColor("#e0e7ff"))
            p.drawText(srect, Qt.AlignCenter, f"LOGO\n{intro_off:.1f}s")

        # Draw clips (shifted by intro_off)
        for seg in segs:
            x1 = self._time_to_x(intro_off + seg.timeline_start)
            x2 = self._time_to_x(intro_off + seg.timeline_end)
            rect = QRectF(x1, TRACK_TOP, max(12.0, x2 - x1), TRACK_H)

            is_sel = seg.clip_index == self._selected_index
            p.save()
            p.setClipRect(rect)

            # Filmstrip thumbnails background
            p.fillRect(rect, QColor("#151c2e"))
            thumbs = self._thumbnails.get(seg.clip.id)
            if thumbs:
                tile_w = rect.width() / float(len(thumbs))
                for idx, pm in enumerate(thumbs):
                    tr = QRectF(rect.left() + idx * tile_w, rect.top(), tile_w + 1, rect.height())
                    p.drawPixmap(tr.toRect(), pm)
                p.fillRect(rect, QColor(9, 12, 22, 125))

            # Label + speed badge
            p.setFont(clip_font)
            p.setPen(QColor("#f8fafc"))
            speed_tag = f"  {seg.clip.speed:g}x" if abs(seg.clip.speed - 1.0) > 1e-3 else ""
            caption = f"{seg.clip.label}{speed_tag} ({seg.clip.output_duration:.1f}s)"
            p.drawText(rect.adjusted(10, 4, -10, -4), Qt.AlignTop | Qt.AlignLeft, caption)

            # Transition badge
            if seg.effective_transition_in > 0.0 and seg.clip.transition_in != "none":
                p.setPen(QColor("#38bdf8"))
                p.drawText(
                    rect.adjusted(10, 0, -6, -4),
                    Qt.AlignBottom | Qt.AlignLeft,
                    f"⇄ {seg.clip.transition_in} {seg.effective_transition_in:.1f}s",
                )

            p.restore()

            # Border & trim edge handles
            border_color = QColor("#818cf8") if is_sel else QColor("#2a3552")
            p.setPen(QPen(border_color, 2.0 if is_sel else 1.2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(rect, 6.0, 6.0)

            if is_sel:
                p.setBrush(QColor("#22d3ee"))
                p.setPen(Qt.NoPen)
                p.drawRoundedRect(QRectF(rect.left(), rect.top() + 8, 4.0, rect.height() - 16), 2.0, 2.0)
                p.drawRoundedRect(QRectF(rect.right() - 4.0, rect.top() + 8, 4.0, rect.height() - 16), 2.0, 2.0)

        # Draw optional End Logo Slate AFTER the final clip
        if outro_off > 0.05:
            ex1 = self._time_to_x(intro_off + video_dur)
            ex2 = self._time_to_x(total)
            erect = QRectF(ex1, TRACK_TOP, max(18.0, ex2 - ex1), TRACK_H)
            p.fillRect(erect, QColor("#1e1b4b"))
            p.setPen(QPen(QColor("#818cf8"), 1.5))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(erect, 6.0, 6.0)
            p.setFont(clip_font)
            p.setPen(QColor("#e0e7ff"))
            p.drawText(erect, Qt.AlignCenter, f"LOGO\n{outro_off:.1f}s")

        # Draw playhead needle
        px = self._time_to_x(self._playhead)
        p.setPen(QPen(QColor("#f43f5e"), 2.0))
        p.drawLine(QPointF(px, 0), QPointF(px, self.height()))
        p.setBrush(QColor("#f43f5e"))
        p.setPen(Qt.NoPen)
        p.drawPolygon([QPointF(px - 6, 0), QPointF(px + 6, 0), QPointF(px, 9)])

        p.end()

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.LeftButton:
            return
        pos = event.position()
        intro_off = self._timeline.intro_slate_duration()

        # Check highlight marker click on ruler
        if pos.y() <= RULER_H:
            for hl in self._highlights:
                out_t = intro_off + hl.timeline_time_s
                hx = self._time_to_x(out_t)
                if abs(pos.x() - hx) <= 7.0:
                    self.set_playhead(out_t)
                    self.playhead_changed.emit(self._playhead)
                    self.highlight_clicked.emit(out_t, hl.marker.label)
                    return

            self._dragging_playhead = True
            t = self._x_to_time(pos.x())
            self.set_playhead(t)
            self.playhead_changed.emit(t)
            return

        # Check clip hit / trim handle hit
        segs = self._timeline.segments()
        if TRACK_TOP <= pos.y() <= TRACK_TOP + TRACK_H:
            for seg in segs:
                x1 = self._time_to_x(intro_off + seg.timeline_start)
                x2 = self._time_to_x(intro_off + seg.timeline_end)
                if x1 - 4 <= pos.x() <= x2 + 4:
                    self._selected_index = seg.clip_index
                    self.clip_selected.emit(seg.clip_index)
                    if abs(pos.x() - x1) <= EDGE_HANDLE_PX:
                        self._dragging_trim = "left"
                        self._trim_clip_index = seg.clip_index
                        self.update()
                        return
                    if abs(pos.x() - x2) <= EDGE_HANDLE_PX:
                        self._dragging_trim = "right"
                        self._trim_clip_index = seg.clip_index
                        self.update()
                        return
                    # Otherwise scrub playhead directly on click
                    self._dragging_playhead = True
                    t = self._x_to_time(pos.x())
                    self.set_playhead(t)
                    self.playhead_changed.emit(t)
                    return
            # Clicking on Start/End Logo slate scrubs playhead right into the logo slate!
            self._dragging_playhead = True
            t = self._x_to_time(pos.x())
            self.set_playhead(t)
            self.playhead_changed.emit(t)

    def mouseMoveEvent(self, event) -> None:
        pos = event.position()
        intro_off = self._timeline.intro_slate_duration()
        if self._dragging_playhead:
            t = self._x_to_time(pos.x())
            self.set_playhead(t)
            self.playhead_changed.emit(t)
            return

        if self._dragging_trim and 0 <= self._trim_clip_index < len(self._timeline.clips):
            segs = self._timeline.segments()
            seg = segs[self._trim_clip_index]
            clip = seg.clip
            assert clip.out_point is not None
            vid_t = self._x_to_time(pos.x()) - intro_off
            if self._dragging_trim == "left":
                delta_out = vid_t - seg.timeline_start
                new_in = clip.in_point + delta_out * clip.speed
                new_in = max(0.0, min(new_in, clip.out_point - 0.2))
                self.clip_trimmed.emit(self._trim_clip_index, new_in, clip.out_point)
            elif self._dragging_trim == "right":
                delta_out = vid_t - seg.timeline_start
                new_out = clip.in_point + delta_out * clip.speed
                new_out = max(clip.in_point + 0.2, min(new_out, clip.media_info.duration))
                self.clip_trimmed.emit(self._trim_clip_index, clip.in_point, new_out)
            return

        # Update hover tooltip for highlight markers & resize cursor
        if pos.y() <= RULER_H:
            for hl in self._highlights:
                out_t = intro_off + hl.timeline_time_s
                if abs(pos.x() - self._time_to_x(out_t)) <= 7.0:
                    self.setToolTip(f"{hl.marker.label} @ {_fmt_tc(out_t)}")
                    self.setCursor(Qt.PointingHandCursor)
                    return
        self.setToolTip("")
        self.setCursor(Qt.ArrowCursor)

    def mouseReleaseEvent(self, event) -> None:
        self._dragging_playhead = False
        self._dragging_trim = None
        self._trim_clip_index = -1


class TimelineWidget(QWidget):
    """Complete timeline dock combining transport bar, clip splicer, highlight markers, and PiP lane."""

    play_toggled = Signal(bool)
    playhead_changed = Signal(float)
    import_videos_requested = Signal()
    import_folder_requested = Signal()
    import_pip_requested = Signal()
    timeline_modified = Signal()

    def __init__(self, timeline: Timeline, parent=None) -> None:
        super().__init__(parent)
        self._timeline = timeline
        self._selected_index: int = -1
        self._syncing_ui = False

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 4, 6, 6)
        root.setSpacing(5)

        # Row 1: Transport & clip editing toolbar
        bar = QHBoxLayout()
        bar.setSpacing(6)

        self._btn_play = QPushButton("▶ Play")
        self._btn_play.setCheckable(True)
        self._btn_play.setProperty("accent", "true")
        self._btn_play.toggled.connect(self._on_play_toggled)
        bar.addWidget(self._btn_play)

        self._lbl_timecode = QLabel("00:00.0 / 00:00.0")
        self._lbl_timecode.setStyleSheet("font-family: Consolas, monospace; font-weight: 700; color: #00d4ff;")
        bar.addWidget(self._lbl_timecode)

        bar.addSpacing(8)

        btn_import = QPushButton("+ Import Video(s)")
        btn_import.clicked.connect(self.import_videos_requested.emit)
        bar.addWidget(btn_import)

        btn_folder = QPushButton("+ Folder (GoPro Stitch)")
        btn_folder.clicked.connect(self.import_folder_requested.emit)
        bar.addWidget(btn_folder)

        self._btn_split = QPushButton("✂ Split")
        self._btn_split.clicked.connect(self._on_split)
        bar.addWidget(self._btn_split)

        self._btn_left = QPushButton("◀")
        self._btn_left.setToolTip("Move selected clip left")
        self._btn_left.setFixedWidth(30)
        self._btn_left.clicked.connect(lambda: self._on_move(-1))
        bar.addWidget(self._btn_left)

        self._btn_right = QPushButton("▶")
        self._btn_right.setToolTip("Move selected clip right")
        self._btn_right.setFixedWidth(30)
        self._btn_right.clicked.connect(lambda: self._on_move(1))
        bar.addWidget(self._btn_right)

        self._btn_delete = QPushButton("🗑 Delete")
        self._btn_delete.setProperty("danger", "true")
        self._btn_delete.clicked.connect(self._on_delete)
        bar.addWidget(self._btn_delete)

        bar.addStretch(1)

        # Selected clip quick controls: In/Out, Speed, Transition
        bar.addWidget(QLabel("In:"))
        self._spin_in = QDoubleSpinBox()
        self._spin_in.setRange(0.0, 99999.0)
        self._spin_in.setSingleStep(0.5)
        self._spin_in.setSuffix("s")
        self._spin_in.setFixedWidth(72)
        self._spin_in.valueChanged.connect(self._on_trim_spin_changed)
        bar.addWidget(self._spin_in)

        bar.addWidget(QLabel("Out:"))
        self._spin_out = QDoubleSpinBox()
        self._spin_out.setRange(0.1, 99999.0)
        self._spin_out.setSingleStep(0.5)
        self._spin_out.setSuffix("s")
        self._spin_out.setFixedWidth(72)
        self._spin_out.valueChanged.connect(self._on_trim_spin_changed)
        bar.addWidget(self._spin_out)

        bar.addWidget(QLabel("Speed:"))
        self._combo_speed = QComboBox()
        for sp in SPEED_PRESETS:
            self._combo_speed.addItem(f"{sp:g}x", sp)
        self._combo_speed.setCurrentIndex(SPEED_PRESETS.index(1.0))
        self._combo_speed.setFixedWidth(64)
        self._combo_speed.currentIndexChanged.connect(self._on_speed_changed)
        bar.addWidget(self._combo_speed)

        bar.addWidget(QLabel("Transition:"))
        self._combo_trans = QComboBox()
        for tr in SUPPORTED_TRANSITIONS:
            self._combo_trans.addItem(tr, tr)
        self._combo_trans.setFixedWidth(96)
        self._combo_trans.currentIndexChanged.connect(self._on_transition_changed)
        bar.addWidget(self._combo_trans)

        self._spin_trans_dur = QDoubleSpinBox()
        self._spin_trans_dur.setRange(0.1, 2.5)
        self._spin_trans_dur.setSingleStep(0.1)
        self._spin_trans_dur.setValue(0.5)
        self._spin_trans_dur.setSuffix("s")
        self._spin_trans_dur.setFixedWidth(62)
        self._spin_trans_dur.valueChanged.connect(self._on_transition_changed)
        bar.addWidget(self._spin_trans_dur)

        root.addLayout(bar)

        # Row 2: Interactive timeline canvas
        self.track_canvas = TimelineTrackCanvas(timeline, self)
        self.track_canvas.playhead_changed.connect(self._on_canvas_playhead)
        self.track_canvas.clip_selected.connect(self._on_clip_selected)
        self.track_canvas.clip_trimmed.connect(self._on_clip_trimmed_drag)
        root.addWidget(self.track_canvas)

        # Row 3: Optional Multi-Cam PiP lane strip
        pip_bar = QHBoxLayout()
        pip_bar.setSpacing(8)
        lbl_pip = QLabel("Multi-Cam PiP:")
        lbl_pip.setStyleSheet("color: #94a3b8; font-weight: 600;")
        pip_bar.addWidget(lbl_pip)

        btn_add_pip = QPushButton("+ Add Rear / PiP Clip")
        btn_add_pip.clicked.connect(self.import_pip_requested.emit)
        pip_bar.addWidget(btn_add_pip)

        self._chk_pip_enabled = QCheckBox("Enabled")
        self._chk_pip_enabled.toggled.connect(self._on_pip_controls_changed)
        pip_bar.addWidget(self._chk_pip_enabled)

        self._chk_pip_flip = QCheckBox("Mirror / H-Flip (Rear Cam)")
        self._chk_pip_flip.toggled.connect(self._on_pip_controls_changed)
        pip_bar.addWidget(self._chk_pip_flip)

        pip_bar.addWidget(QLabel("Offset:"))
        self._spin_pip_offset = QDoubleSpinBox()
        self._spin_pip_offset.setRange(-3600.0, 3600.0)
        self._spin_pip_offset.setSingleStep(0.2)
        self._spin_pip_offset.setSuffix("s")
        self._spin_pip_offset.setFixedWidth(80)
        self._spin_pip_offset.valueChanged.connect(self._on_pip_controls_changed)
        pip_bar.addWidget(self._spin_pip_offset)

        self._combo_pip_pos = QComboBox()
        self._combo_pip_pos.addItem("Top-Right", (0.72, 0.04))
        self._combo_pip_pos.addItem("Top-Left", (0.03, 0.04))
        self._combo_pip_pos.addItem("Bottom-Right", (0.72, 0.70))
        self._combo_pip_pos.addItem("Bottom-Left", (0.03, 0.70))
        self._combo_pip_pos.currentIndexChanged.connect(self._on_pip_controls_changed)
        pip_bar.addWidget(self._combo_pip_pos)

        self._lbl_pip_name = QLabel("No PiP clip loaded")
        self._lbl_pip_name.setStyleSheet("color: #64748b;")
        pip_bar.addWidget(self._lbl_pip_name, 1)

        self._btn_remove_pip = QPushButton("Remove PiP")
        self._btn_remove_pip.clicked.connect(self._on_remove_pip)
        pip_bar.addWidget(self._btn_remove_pip)

        root.addLayout(pip_bar)
        self.refresh()

    def set_timeline(self, timeline: Timeline) -> None:
        self._timeline = timeline
        self.track_canvas.set_timeline(timeline)
        self._selected_index = 0 if timeline.clips else -1
        self.refresh()

    def set_playing(self, playing: bool) -> None:
        self._btn_play.blockSignals(True)
        self._btn_play.setChecked(playing)
        self._btn_play.setText("⏸ Pause" if playing else "▶ Play")
        self._btn_play.blockSignals(False)

    def set_playhead(self, t: float) -> None:
        self.track_canvas.set_playhead(t)
        self._lbl_timecode.setText(f"{_fmt_tc(t)} / {_fmt_tc(self._timeline.total_duration())}")

    def set_highlights(self, highlights: List[TimelineHighlight]) -> None:
        self.track_canvas.set_highlights(highlights)

    def refresh(self) -> None:
        self._syncing_ui = True
        try:
            n = len(self._timeline.clips)
            if n == 0:
                self._selected_index = -1
            elif self._selected_index < 0 or self._selected_index >= n:
                self._selected_index = 0

            self.track_canvas.set_selected_index(self._selected_index)
            has_sel = 0 <= self._selected_index < n

            for w in (
                self._btn_split,
                self._btn_left,
                self._btn_right,
                self._btn_delete,
                self._spin_in,
                self._spin_out,
                self._combo_speed,
                self._combo_trans,
                self._spin_trans_dur,
            ):
                w.setEnabled(has_sel)

            if has_sel:
                clip = self._timeline.clips[self._selected_index]
                assert clip.out_point is not None
                self._spin_in.setMaximum(max(0.0, clip.media_info.duration - 0.1))
                self._spin_in.setValue(clip.in_point)
                self._spin_out.setMaximum(max(0.2, clip.media_info.duration))
                self._spin_out.setValue(clip.out_point)

                best_idx = min(
                    range(len(SPEED_PRESETS)),
                    key=lambda i: abs(SPEED_PRESETS[i] - clip.speed),
                )
                self._combo_speed.setCurrentIndex(best_idx)

                tr_idx = self._combo_trans.findData(clip.transition_in)
                self._combo_trans.setCurrentIndex(max(0, tr_idx))
                self._combo_trans.setEnabled(self._selected_index > 0)
                self._spin_trans_dur.setEnabled(
                    self._selected_index > 0 and clip.transition_in != "none"
                )
                if clip.transition_duration > 0:
                    self._spin_trans_dur.setValue(clip.transition_duration)

            # PiP controls
            pip = self._timeline.pip_clip
            has_pip = pip is not None
            for w in (
                self._chk_pip_enabled,
                self._chk_pip_flip,
                self._spin_pip_offset,
                self._combo_pip_pos,
                self._btn_remove_pip,
            ):
                w.setEnabled(has_pip)

            if pip is not None:
                self._chk_pip_enabled.setChecked(pip.enabled)
                self._chk_pip_flip.setChecked(pip.horizontal_flip)
                self._spin_pip_offset.setValue(pip.timeline_offset_s)
                self._lbl_pip_name.setText(Path(pip.source_path).name)
                self._lbl_pip_name.setStyleSheet("color: #38bdf8;")
            else:
                self._chk_pip_enabled.setChecked(False)
                self._chk_pip_flip.setChecked(False)
                self._lbl_pip_name.setText("No PiP clip loaded")
                self._lbl_pip_name.setStyleSheet("color: #64748b;")

            self._lbl_timecode.setText(
                f"{_fmt_tc(self.track_canvas._playhead)} / {_fmt_tc(self._timeline.output_duration())}"
            )
            self.track_canvas.update()
        finally:
            self._syncing_ui = False

    def _on_play_toggled(self, checked: bool) -> None:
        self._btn_play.setText("⏸ Pause" if checked else "▶ Play")
        self.play_toggled.emit(checked)

    def _on_canvas_playhead(self, t: float) -> None:
        self._lbl_timecode.setText(f"{_fmt_tc(t)} / {_fmt_tc(self._timeline.output_duration())}")
        self.playhead_changed.emit(t)

    def _on_clip_selected(self, idx: int) -> None:
        self._selected_index = idx
        self.refresh()

    def _on_clip_trimmed_drag(self, idx: int, new_in: float, new_out: float) -> None:
        self._timeline.trim_clip(idx, new_in, new_out)
        self.refresh()
        self.timeline_modified.emit()

    def _on_trim_spin_changed(self) -> None:
        if self._syncing_ui or not (0 <= self._selected_index < len(self._timeline.clips)):
            return
        self._timeline.trim_clip(
            self._selected_index, self._spin_in.value(), self._spin_out.value()
        )
        self.refresh()
        self.timeline_modified.emit()

    def _on_speed_changed(self) -> None:
        if self._syncing_ui or not (0 <= self._selected_index < len(self._timeline.clips)):
            return
        speed = float(self._combo_speed.currentData() or 1.0)
        self._timeline.set_clip_speed(self._selected_index, speed)
        self.refresh()
        self.timeline_modified.emit()

    def _on_transition_changed(self) -> None:
        if self._syncing_ui or not (0 <= self._selected_index < len(self._timeline.clips)):
            return
        tr = str(self._combo_trans.currentData() or "none")
        dur = self._spin_trans_dur.value()
        self._timeline.set_clip_transition(self._selected_index, tr, dur)
        self.refresh()
        self.timeline_modified.emit()

    def _on_split(self) -> None:
        vid_t = self.track_canvas._playhead - self._timeline.intro_slate_duration()
        res = self._timeline.split_clip_at(vid_t)
        if res is not None:
            self.refresh()
            self.timeline_modified.emit()

    def _on_move(self, delta: int) -> None:
        if not (0 <= self._selected_index < len(self._timeline.clips)):
            return
        target = self._selected_index + delta
        if 0 <= target < len(self._timeline.clips):
            self._timeline.move_clip(self._selected_index, target)
            self._selected_index = target
            self.refresh()
            self.timeline_modified.emit()

    def _on_delete(self) -> None:
        if not (0 <= self._selected_index < len(self._timeline.clips)):
            return
        self._timeline.remove_clip(self._selected_index)
        self._selected_index = min(self._selected_index, len(self._timeline.clips) - 1)
        self.refresh()
        self.timeline_modified.emit()

    def _on_pip_controls_changed(self) -> None:
        if self._syncing_ui or self._timeline.pip_clip is None:
            return
        pip = self._timeline.pip_clip
        pip.enabled = self._chk_pip_enabled.isChecked()
        pip.horizontal_flip = self._chk_pip_flip.isChecked()
        pip.timeline_offset_s = self._spin_pip_offset.value()
        pos_data = self._combo_pip_pos.currentData()
        if isinstance(pos_data, tuple):
            pip.x, pip.y = pos_data
        self.timeline_modified.emit()

    def _on_remove_pip(self) -> None:
        self._timeline.pip_clip = None
        self.refresh()
        self.timeline_modified.emit()
